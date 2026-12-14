"""PostgreSQL Store (psycopg 3 + connection pool).

The SQL lives in module-level constants so you can read it, paste it into psql and see what happens.
Idempotency is enforced by the UNIQUE constraint on events.event_id, not by Python code:
two concurrent requests with the same event can both reach the INSERT; only one row survives.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from psycopg import Connection
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from commerceflow.domain.models import NormalizedOrder
from commerceflow.domain.rules import RuleResult
from commerceflow.store.base import (
    EventRecord,
    ExecutionRecord,
    IngestOutcome,
    Job,
    LLMCallRecord,
    NewJob,
    ReviewRecord,
    StoredOrder,
    TicketRecord,
)

INSERT_EVENT = """
INSERT INTO events (event_id, topic, external_order_id, delivery_id, payload)
VALUES (%(event_id)s, %(topic)s, %(external_order_id)s, %(delivery_id)s, %(payload)s)
ON CONFLICT (event_id) DO NOTHING
RETURNING id
"""

# Apply only if the incoming state is not older than what we have (out-of-order protection).
UPSERT_ORDER = """
INSERT INTO orders (external_id, number, status, currency, total, billing_country, shipping_country,
                    modified_at, data)
VALUES (%(external_id)s, %(number)s, %(status)s, %(currency)s, %(total)s, %(billing_country)s,
        %(shipping_country)s, %(modified_at)s, %(data)s)
ON CONFLICT (external_id) DO UPDATE SET
    number = EXCLUDED.number,
    status = EXCLUDED.status,
    currency = EXCLUDED.currency,
    total = EXCLUDED.total,
    billing_country = EXCLUDED.billing_country,
    shipping_country = EXCLUDED.shipping_country,
    modified_at = EXCLUDED.modified_at,
    data = EXCLUDED.data,
    updated_at = now()
WHERE orders.modified_at <= EXCLUDED.modified_at
RETURNING id
"""

SELECT_ORDER = """
SELECT external_id, status, currency, total::text AS total, modified_at, data, route, flags, needs_review
FROM orders WHERE external_id = %(external_id)s
"""

LIST_ORDERS = """
SELECT external_id, status, currency, total::text AS total, modified_at, data, route, flags, needs_review
FROM orders
WHERE (%(before_id)s::bigint IS NULL OR external_id < %(before_id)s)
ORDER BY external_id DESC
LIMIT %(limit)s
"""

SAVE_RULE_RESULT = """
UPDATE orders SET route = %(route)s, flags = %(flags)s, needs_review = %(needs_review)s, updated_at = now()
WHERE external_id = %(external_id)s
"""

# Relies on the partial unique index "one pending review per order".
# Same flags -> keep everything. Different flags -> the facts changed, so any AI suggestion is stale.
OPEN_REVIEW = """
INSERT INTO reviews (order_external_id, flags)
VALUES (%(external_id)s, %(flags)s)
ON CONFLICT (order_external_id) WHERE status = 'pending' DO UPDATE SET
    ai_status  = CASE WHEN reviews.flags = EXCLUDED.flags THEN reviews.ai_status ELSE 'not_requested' END,
    ai_result  = CASE WHEN reviews.flags = EXCLUDED.flags THEN reviews.ai_result ELSE NULL END,
    ai_error   = CASE WHEN reviews.flags = EXCLUDED.flags THEN reviews.ai_error ELSE NULL END,
    flags      = EXCLUDED.flags,
    updated_at = now()
RETURNING id, (xmax = 0) AS created
"""

REVIEW_COLUMNS = """id, order_external_id, status, flags, ai_status, ai_result, ai_error,
                    decided_by, decision_reason, decided_at, created_at, woo_note_id, woo_note_at"""
SELECT_REVIEW = f"SELECT {REVIEW_COLUMNS} FROM reviews WHERE id = %(id)s"
LIST_REVIEWS = f"""
SELECT {REVIEW_COLUMNS} FROM reviews
WHERE id > %(after_id)s AND (%(status)s::text IS NULL OR status = %(status)s)
ORDER BY id LIMIT %(limit)s
"""

DECIDE_REVIEW = f"""
UPDATE reviews
SET status = %(status)s, decided_by = %(reviewer)s, decision_reason = %(reason)s,
    decided_at = now(), updated_at = now()
WHERE id = %(id)s AND status = 'pending'
RETURNING {REVIEW_COLUMNS}
"""

INSERT_REVIEW_AUDIT = """
INSERT INTO audit_log (actor, action, entity_type, entity_id, details, correlation_id)
VALUES (%(actor)s, %(action)s, 'review', %(entity_id)s, %(details)s, %(correlation_id)s)
"""

LIST_REVIEW_AUDIT = """
SELECT id, actor, action, entity_id, correlation_id, created_at,
       details -> 'order_id' AS order_id,
       details -> 'ai_suggestion' AS ai_suggestion,
       details -> 'ai_agreed' AS ai_agreed
FROM audit_log
WHERE entity_type = 'review'
  AND action IN ('review.approved', 'review.rejected')
  AND (%(before_id)s::bigint IS NULL OR id < %(before_id)s)
ORDER BY id DESC
LIMIT %(limit)s
"""

REVIEW_AGREEMENT_STATS = """
SELECT count(*) AS decision_count,
       count(*) FILTER (WHERE jsonb_typeof(details -> 'ai_agreed') = 'boolean') AS comparable_count,
       count(*) FILTER (WHERE details -> 'ai_agreed' = 'true'::jsonb) AS agreed_count
FROM audit_log
WHERE entity_type = 'review' AND action IN ('review.approved', 'review.rejected')
"""

SET_REVIEW_AI = """
UPDATE reviews SET ai_status = %(ai_status)s, ai_result = %(ai_result)s, ai_error = %(ai_error)s, updated_at = now()
WHERE id = %(id)s
"""

# The WHERE clause is the guard: two workers asking at the same time -> the second one updates no row.
MARK_AI_REQUESTED = """
UPDATE reviews SET ai_status = 'pending', ai_error = NULL, updated_at = now()
WHERE id = %(id)s AND status = 'pending'
  AND (ai_status = 'not_requested' OR (%(retry_failed)s AND ai_status = 'failed'))
RETURNING id
"""

# --- jobs --------------------------------------------------------------------------------------

INSERT_TICKET = """
INSERT INTO tickets (subject, body, order_external_id)
VALUES (%(subject)s, %(body)s, %(order_external_id)s)
RETURNING id
"""

SELECT_TICKET = """
SELECT id, subject, body, order_external_id, status, triage, triage_error
FROM tickets WHERE id = %(id)s
"""

LIST_TICKETS = """
SELECT id, subject, body, order_external_id, status, triage, triage_error
FROM tickets
WHERE (%(status)s::text IS NULL OR status = %(status)s)
  AND (%(before_id)s::bigint IS NULL OR id < %(before_id)s)
ORDER BY id DESC
LIMIT %(limit)s
"""

SET_TICKET_TRIAGE = """
UPDATE tickets
SET status = %(status)s, triage = %(triage)s, triage_error = %(error)s, updated_at = now()
WHERE id = %(id)s AND status = 'new'
"""

INSERT_JOB = """
INSERT INTO jobs (kind, payload, dedupe_key, max_attempts, run_after)
VALUES (%(kind)s, %(payload)s, %(dedupe_key)s, %(max_attempts)s, COALESCE(%(run_after)s, now()))
ON CONFLICT (dedupe_key) DO NOTHING
RETURNING id
"""

# SKIP LOCKED: if another worker is holding a row, don't wait for it, take the next one.
# Many workers can poll the same table without blocking each other or taking the same job.
CLAIM_JOB = """
WITH next_job AS (
    SELECT id FROM jobs
    WHERE status = 'queued' AND run_after <= %(now)s
    ORDER BY run_after, id
    LIMIT 1
    FOR UPDATE SKIP LOCKED
)
UPDATE jobs AS j
SET status = 'running', attempts = j.attempts + 1, locked_by = %(worker)s, locked_at = %(now)s,
    updated_at = %(now)s
FROM next_job
WHERE j.id = next_job.id
RETURNING j.id, j.kind, j.payload, j.status, j.attempts, j.max_attempts, j.run_after, j.last_error,
          j.locked_by, j.locked_at, j.created_at
"""

FINISH_JOB = """
UPDATE jobs SET status = %(status)s, locked_by = NULL, locked_at = NULL,
    last_error = COALESCE(%(error)s, last_error),
    run_after = COALESCE(%(run_after)s, run_after),
    updated_at = now()
WHERE id = %(id)s
RETURNING attempts
"""

INSERT_EXECUTION = """
INSERT INTO executions (job_id, attempt, outcome, duration_ms, error)
VALUES (%(job_id)s, %(attempt)s, %(outcome)s, %(duration_ms)s, %(error)s)
"""

REQUEUE_STALE = """
UPDATE jobs
SET status = CASE WHEN attempts >= max_attempts THEN 'dead' ELSE 'queued' END,
    locked_by = NULL, locked_at = NULL,
    last_error = 'lock expired (worker crashed or hung)', updated_at = now()
WHERE status = 'running' AND locked_at < %(cutoff)s
RETURNING id
"""

JOB_COLUMNS = ("id, kind, payload, status, attempts, max_attempts, run_after, last_error, "
               "locked_by, locked_at, created_at")
SELECT_JOB = f"SELECT {JOB_COLUMNS} FROM jobs WHERE id = %(id)s"
SELECT_JOB_BY_DEDUPE_KEY = f"SELECT {JOB_COLUMNS} FROM jobs WHERE dedupe_key = %(key)s"
REQUEUE_DEAD = """
UPDATE jobs
SET status = 'queued', attempts = 0, run_after = now(), locked_by = NULL, locked_at = NULL, updated_at = now()
WHERE kind = %(kind)s AND status = 'dead'
RETURNING id
"""

# Only the first time: a retried job that finds its note again must not write a second audit row.
RECORD_REVIEW_NOTE = """
UPDATE reviews SET woo_note_id = %(note_id)s, woo_note_at = now(), updated_at = now()
WHERE id = %(id)s AND woo_note_id IS NULL AND status IN ('approved', 'rejected')
RETURNING order_external_id
"""
LIST_JOBS = f"""
SELECT {JOB_COLUMNS} FROM jobs WHERE (%(status)s::text IS NULL OR status = %(status)s)
ORDER BY id DESC LIMIT %(limit)s
"""
LIST_EXECUTIONS = """
SELECT id, job_id, attempt, outcome, duration_ms, error, finished_at FROM executions
WHERE (%(job_id)s::bigint IS NULL OR job_id = %(job_id)s)
ORDER BY id DESC LIMIT %(limit)s
"""

# --- LLM usage ---------------------------------------------------------------------------------

INSERT_LLM_CALL = """
INSERT INTO llm_calls (provider, model, purpose, outcome, latency_ms, input_tokens, output_tokens,
                       cost_estimate, error)
VALUES (%(provider)s, %(model)s, %(purpose)s, %(outcome)s, %(latency_ms)s, %(input_tokens)s,
        %(output_tokens)s, %(cost_estimate)s, %(error)s)
"""
LIST_LLM_CALLS = """
SELECT id, provider, model, purpose, outcome, latency_ms, input_tokens, output_tokens, cost_estimate, error,
       created_at
FROM llm_calls ORDER BY id DESC LIMIT %(limit)s
"""


class PostgresStore:
    def __init__(self, database_url: str, *, min_size: int = 1, max_size: int = 10) -> None:
        # connection_class and row_factory go together: rows come back as dicts, and mypy knows it.
        self.pool: ConnectionPool[Connection[DictRow]] = ConnectionPool(
            database_url,
            connection_class=Connection[DictRow],
            kwargs={"row_factory": dict_row},
            min_size=min_size,
            max_size=max_size,
            open=True,
        )

    def close(self) -> None:
        self.pool.close()

    def ping(self) -> bool:
        with self.pool.connection(timeout=2.0) as conn:
            conn.execute("SELECT 1")
        return True

    # --- events + orders --------------------------------------------------------------------
    def ingest_order_event(self, event: EventRecord, order: NormalizedOrder,
                           job: NewJob | None = None) -> IngestOutcome:
        # One transaction: the event, the order change and the job are saved together, or none of them.
        with self.pool.connection() as conn, conn.transaction():
            inserted = conn.execute(INSERT_EVENT, {
                "event_id": event.event_id,
                "topic": event.topic,
                "external_order_id": event.external_order_id,
                "delivery_id": event.delivery_id,
                "payload": Jsonb(event.payload),
            }).fetchone()
            if inserted is None:  # ON CONFLICT DO NOTHING returned no row -> seen before
                return IngestOutcome(inserted=False, order_applied=False)
            applied = conn.execute(UPSERT_ORDER, self._order_params(order)).fetchone() is not None
            job_id = None
            if applied and job is not None:
                row = conn.execute(INSERT_JOB, self._job_params(job, None)).fetchone()
                job_id = int(row["id"]) if row else None
            return IngestOutcome(inserted=True, order_applied=applied, job_id=job_id)

    @staticmethod
    def _order_params(order: NormalizedOrder) -> dict[str, Any]:
        return {
            "external_id": order.external_id,
            "number": order.number,
            "status": order.status,
            "currency": order.currency,
            "total": order.total,  # Decimal -> NUMERIC, exact
            "billing_country": order.billing_country,
            "shipping_country": order.shipping_country,
            "modified_at": order.modified_at,  # tz-aware UTC -> TIMESTAMPTZ
            "data": Jsonb(order.model_dump(mode="json")),
        }

    def get_order(self, external_id: int) -> StoredOrder | None:
        with self.pool.connection() as conn:
            row = conn.execute(SELECT_ORDER, {"external_id": external_id}).fetchone()
        if row is None:
            return None
        return StoredOrder(
            external_id=row["external_id"],
            status=row["status"],
            currency=row["currency"],
            total=row["total"],
            modified_at=row["modified_at"],
            data=row["data"],
            extra={"route": row["route"], "flags": row["flags"], "needs_review": row["needs_review"]},
        )

    def count_events(self) -> int:
        with self.pool.connection() as conn:
            row = conn.execute("SELECT count(*) AS n FROM events").fetchone()
        return int(row["n"]) if row else 0

    def list_orders(self, *, before_id: int | None = None, limit: int = 25) -> list[StoredOrder]:
        with self.pool.connection() as conn:
            rows = conn.execute(LIST_ORDERS, {"before_id": before_id, "limit": limit}).fetchall()
        return [
            StoredOrder(
                external_id=row["external_id"], status=row["status"], currency=row["currency"],
                total=row["total"], modified_at=row["modified_at"], data=row["data"],
                extra={"route": row["route"], "flags": row["flags"], "needs_review": row["needs_review"]},
            )
            for row in rows
        ]

    def list_order_ids(self) -> list[int]:
        with self.pool.connection() as conn:
            rows = conn.execute("SELECT external_id FROM orders ORDER BY external_id").fetchall()
        return [int(r["external_id"]) for r in rows]

    # --- rules + review queue ---------------------------------------------------------------
    def save_rule_result(self, external_id: int, result: RuleResult) -> None:
        with self.pool.connection() as conn:
            conn.execute(SAVE_RULE_RESULT, {
                "external_id": external_id,
                "route": result.route.value,
                "flags": Jsonb([f.to_dict() for f in result.flags]),
                "needs_review": result.needs_review,
            })

    def open_review(self, external_id: int, flags: list[dict[str, Any]]) -> tuple[int, bool]:
        with self.pool.connection() as conn:
            row = conn.execute(OPEN_REVIEW, {"external_id": external_id, "flags": Jsonb(flags)}).fetchone()
        if row is None:  # cannot happen: INSERT ... ON CONFLICT DO UPDATE always returns a row
            raise RuntimeError(f"open_review returned nothing for order {external_id}")
        return int(row["id"]), bool(row["created"])

    def get_review(self, review_id: int) -> ReviewRecord | None:
        with self.pool.connection() as conn:
            row = conn.execute(SELECT_REVIEW, {"id": review_id}).fetchone()
        return ReviewRecord(**row) if row else None

    def list_reviews(
        self, status: str | None = None, limit: int = 100, *, after_id: int = 0,
    ) -> list[ReviewRecord]:
        with self.pool.connection() as conn:
            rows = conn.execute(
                LIST_REVIEWS, {"status": status, "limit": limit, "after_id": after_id},
            ).fetchall()
        return [ReviewRecord(**r) for r in rows]

    def decide_review(
        self, review_id: int, status: str, reviewer: str, reason: str,
        correlation_id: str | None = None, follow_up: NewJob | None = None,
    ) -> ReviewRecord | None:
        if status not in {"approved", "rejected"}:
            raise ValueError("review status must be approved or rejected")

        with self.pool.connection() as conn, conn.transaction():
            row = conn.execute(DECIDE_REVIEW, {
                "id": review_id, "status": status, "reviewer": reviewer, "reason": reason,
            }).fetchone()
            if row is None:
                return None

            review = ReviewRecord(**row)
            suggestion = (review.ai_result or {}).get("suggested_action")
            agreed = None
            if suggestion == "approve":
                agreed = status == "approved"
            elif suggestion in ("hold", "escalate"):
                agreed = status == "rejected"

            conn.execute(INSERT_REVIEW_AUDIT, {
                "actor": reviewer,
                "action": f"review.{status}",
                "entity_id": str(review.id),
                "correlation_id": correlation_id,
                "details": Jsonb({
                    "order_id": review.order_external_id,
                    "decision": status,
                    "flags": [flag["code"] for flag in review.flags if "code" in flag],
                    "ai_suggestion": suggestion,
                    "ai_agreed": agreed,
                }),
            })
            if follow_up is not None:  # e.g. the WooCommerce note: stored with the decision, or not at all
                conn.execute(INSERT_JOB, self._job_params(follow_up, None))

        return review

    def record_review_note(self, review_id: int, note_id: int, created: bool,
                           *, hold_from: datetime | None = None) -> bool:
        with self.pool.connection() as conn, conn.transaction():
            row = conn.execute(RECORD_REVIEW_NOTE, {"id": review_id, "note_id": note_id}).fetchone()
            if row is None:
                return False
            if hold_from is not None:
                conn.execute(
                    """UPDATE orders SET status = 'on-hold', data = jsonb_set(data, '{status}', '"on-hold"'),
                                         updated_at = now()
                       WHERE external_id = %s AND modified_at = %s AND status IN ('pending', 'processing')""",
                    (row["order_external_id"], hold_from),
                )
            conn.execute(INSERT_REVIEW_AUDIT, {
                "actor": "commerceflow",
                "action": "review.woo_note",
                "entity_id": str(review_id),
                "correlation_id": None,
                "details": Jsonb({"order_id": row["order_external_id"], "note_id": note_id, "created": created}),
            })
        return True

    def list_review_audit(self, *, before_id: int | None, limit: int) -> list[dict[str, Any]]:
        with self.pool.connection() as conn:
            return conn.execute(
                LIST_REVIEW_AUDIT, {"before_id": before_id, "limit": limit},
            ).fetchall()

    def review_agreement_counts(self) -> tuple[int, int, int]:
        with self.pool.connection() as conn:
            row = conn.execute(REVIEW_AGREEMENT_STATS).fetchone()
        if row is None:
            raise RuntimeError("review agreement query returned no result")
        return int(row["decision_count"]), int(row["comparable_count"]), int(row["agreed_count"])

    def set_review_ai(self, review_id: int, ai_status: str, ai_result: dict[str, Any] | None = None,
                      ai_error: str | None = None) -> None:
        with self.pool.connection() as conn:
            conn.execute(SET_REVIEW_AI, {"id": review_id, "ai_status": ai_status, "ai_error": ai_error,
                                         "ai_result": Jsonb(ai_result) if ai_result is not None else None})

    def request_review_ai(self, review_id: int, job: NewJob, *, retry_failed: bool = False) -> int | None:
        # One transaction: the review is marked and the job is stored together, or neither (same idea as ingest).
        with self.pool.connection() as conn, conn.transaction():
            if conn.execute(MARK_AI_REQUESTED, {"id": review_id, "retry_failed": retry_failed}).fetchone() is None:
                return None
            row = conn.execute(INSERT_JOB, self._job_params(job, None)).fetchone()
            return int(row["id"]) if row else None

    # --- jobs ---------------------------------------------------------------------------------
    @staticmethod
    def _job_params(job: NewJob, run_after: datetime | None) -> dict[str, Any]:
        return {"kind": job.kind, "payload": Jsonb(job.payload), "dedupe_key": job.dedupe_key,
                "max_attempts": job.max_attempts, "run_after": run_after}

    def add_ticket(self, subject: str, body: str, order_external_id: int | None = None) -> int:
        with self.pool.connection() as conn, conn.transaction():
            row = conn.execute(INSERT_TICKET, {
                "subject": subject,
                "body": body,
                "order_external_id": order_external_id,
            }).fetchone()
            if row is None:
                raise RuntimeError("ticket insert did not return an ID")
            ticket_id = int(row["id"])
            job = NewJob("triage_ticket", {"ticket_id": ticket_id}, dedupe_key=f"triage_ticket:{ticket_id}")
            if conn.execute(INSERT_JOB, self._job_params(job, None)).fetchone() is None:
                raise RuntimeError("ticket triage job was not enqueued")
        return ticket_id

    def get_ticket(self, ticket_id: int) -> TicketRecord | None:
        with self.pool.connection() as conn:
            row = conn.execute(SELECT_TICKET, {"id": ticket_id}).fetchone()
        return TicketRecord(**row) if row else None

    def list_tickets(self, *, status: str | None = None, before_id: int | None = None,
                     limit: int = 25) -> list[TicketRecord]:
        with self.pool.connection() as conn:
            rows = conn.execute(LIST_TICKETS, {"status": status, "before_id": before_id,
                                               "limit": limit}).fetchall()
        return [TicketRecord(**row) for row in rows]

    def set_ticket_triage(self, ticket_id: int, status: str, result: dict[str, Any] | None = None,
                          error: str | None = None) -> None:
        with self.pool.connection() as conn:
            conn.execute(SET_TICKET_TRIAGE, {
                "id": ticket_id,
                "status": status,
                "triage": Jsonb(result) if result is not None else None,
                "error": error,
            })

    def enqueue_job(self, job: NewJob, run_after: datetime | None = None) -> int | None:
        with self.pool.connection() as conn:
            row = conn.execute(INSERT_JOB, self._job_params(job, run_after)).fetchone()
        return int(row["id"]) if row else None

    def claim_job(self, worker_id: str, now: datetime) -> Job | None:
        with self.pool.connection() as conn:
            row = conn.execute(CLAIM_JOB, {"now": now, "worker": worker_id}).fetchone()
        return Job(**row) if row else None

    def _finish(self, job_id: int, status: str, outcome: str, duration_ms: int, error: str | None,
                run_after: datetime | None = None) -> None:
        # The job's new state and its execution record are written together.
        with self.pool.connection() as conn, conn.transaction():
            row = conn.execute(FINISH_JOB, {"id": job_id, "status": status, "error": error,
                                            "run_after": run_after}).fetchone()
            attempt = int(row["attempts"]) if row else 0
            conn.execute(INSERT_EXECUTION, {"job_id": job_id, "attempt": attempt, "outcome": outcome,
                                            "duration_ms": duration_ms, "error": error})

    def complete_job(self, job_id: int, duration_ms: int) -> None:
        self._finish(job_id, "done", "succeeded", duration_ms, None)

    def retry_job(self, job_id: int, run_after: datetime, error: str, duration_ms: int) -> None:
        self._finish(job_id, "queued", "retry", duration_ms, error, run_after)

    def kill_job(self, job_id: int, error: str, duration_ms: int) -> None:
        self._finish(job_id, "dead", "dead", duration_ms, error)

    def requeue_stale_jobs(self, now: datetime, lock_timeout: timedelta) -> int:
        with self.pool.connection() as conn:
            rows = conn.execute(REQUEUE_STALE, {"cutoff": now - lock_timeout}).fetchall()
        return len(rows)

    def get_job(self, job_id: int) -> Job | None:
        with self.pool.connection() as conn:
            row = conn.execute(SELECT_JOB, {"id": job_id}).fetchone()
        return Job(**row) if row else None

    def get_job_by_dedupe_key(self, dedupe_key: str) -> Job | None:
        with self.pool.connection() as conn:
            row = conn.execute(SELECT_JOB_BY_DEDUPE_KEY, {"key": dedupe_key}).fetchone()
        return Job(**row) if row else None

    def requeue_dead_jobs(self, kind: str) -> int:
        with self.pool.connection() as conn:
            return len(conn.execute(REQUEUE_DEAD, {"kind": kind}).fetchall())

    def list_jobs(self, status: str | None = None, limit: int = 100) -> list[Job]:
        with self.pool.connection() as conn:
            rows = conn.execute(LIST_JOBS, {"status": status, "limit": limit}).fetchall()
        return [Job(**r) for r in rows]

    def list_executions(self, job_id: int | None = None, limit: int = 100) -> list[ExecutionRecord]:
        with self.pool.connection() as conn:
            rows = conn.execute(LIST_EXECUTIONS, {"job_id": job_id, "limit": limit}).fetchall()
        return [ExecutionRecord(**r) for r in rows]

    # --- LLM usage ------------------------------------------------------------------------------
    def record_llm_call(self, record: LLMCallRecord) -> None:
        params = {k: getattr(record, k) for k in ("provider", "model", "purpose", "outcome", "latency_ms",
                                                    "input_tokens", "output_tokens", "cost_estimate", "error")}
        with self.pool.connection() as conn:
            conn.execute(INSERT_LLM_CALL, params)

    def list_llm_calls(self, limit: int = 100) -> list[LLMCallRecord]:
        with self.pool.connection() as conn:
            rows = conn.execute(LIST_LLM_CALLS, {"limit": limit}).fetchall()
        return [LLMCallRecord(**r) for r in rows]

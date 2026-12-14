"""In-memory Store for tests and evals. Mirrors PostgresStore semantics, protected by one lock."""

from __future__ import annotations

import itertools
import threading
from datetime import UTC, datetime, timedelta
from typing import Any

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


def _now() -> datetime:
    return datetime.now(UTC)


class InMemoryStore:
    def __init__(self) -> None:
        self._lock = threading.RLock()  # re-entrant: ingest_order_event calls enqueue_job while holding it
        self.events: dict[str, EventRecord] = {}
        self.orders: dict[int, StoredOrder] = {}
        self.reviews: dict[int, ReviewRecord] = {}
        self.jobs: dict[int, Job] = {}
        self.executions: list[ExecutionRecord] = []
        self._dedupe: dict[str, int] = {}
        self._review_ids = itertools.count(1)
        self._job_ids = itertools.count(1)
        self._ticket_ids = itertools.count(1)
        self.tickets: dict[int, TicketRecord] = {}
        self._execution_ids = itertools.count(1)
        self.llm_calls: list[LLMCallRecord] = []
        self.audit: list[dict[str, Any]] = []

    def ping(self) -> bool:
        return True

    # --- events + orders --------------------------------------------------------------------
    def ingest_order_event(self, event: EventRecord, order: NormalizedOrder,
                           job: NewJob | None = None) -> IngestOutcome:
        with self._lock:  # the "transaction"
            if event.event_id in self.events:
                return IngestOutcome(inserted=False, order_applied=False)
            self.events[event.event_id] = event
            applied = self._upsert_order(order)
            job_id = self.enqueue_job(job) if (applied and job is not None) else None
            return IngestOutcome(inserted=True, order_applied=applied, job_id=job_id)

    def _upsert_order(self, order: NormalizedOrder) -> bool:
        current = self.orders.get(order.external_id)
        if current is not None and current.modified_at > order.modified_at:
            return False  # out-of-order delivery: keep the newer state
        extra: dict[str, Any] = current.extra if current else {}
        self.orders[order.external_id] = StoredOrder(
            external_id=order.external_id, status=order.status, currency=order.currency,
            total=str(order.total), modified_at=order.modified_at,
            data=order.model_dump(mode="json"), extra=extra,
        )
        return True

    def get_order(self, external_id: int) -> StoredOrder | None:
        return self.orders.get(external_id)

    def count_events(self) -> int:
        return len(self.events)

    def list_order_ids(self) -> list[int]:
        return sorted(self.orders)

    def list_orders(self, *, before_id: int | None = None, limit: int = 25) -> list[StoredOrder]:
        with self._lock:
            items = [o for o in self.orders.values() if before_id is None or o.external_id < before_id]
        return sorted(items, key=lambda o: o.external_id, reverse=True)[:limit]

    # --- rules + review queue ---------------------------------------------------------------
    def save_rule_result(self, external_id: int, result: RuleResult) -> None:
        with self._lock:
            order = self.orders[external_id]
            order.extra.update(route=result.route.value, flags=[f.to_dict() for f in result.flags],
                               needs_review=result.needs_review)

    def open_review(self, external_id: int, flags: list[dict[str, Any]]) -> tuple[int, bool]:
        with self._lock:
            for review in self.reviews.values():
                if review.order_external_id == external_id and review.status == "pending":
                    if review.flags != flags:  # new facts -> previous AI suggestion is stale
                        review.ai_status, review.ai_result, review.ai_error = "not_requested", None, None
                    review.flags = flags
                    return review.id, False
            review_id = next(self._review_ids)
            self.reviews[review_id] = ReviewRecord(id=review_id, order_external_id=external_id, status="pending",
                                                   flags=flags, created_at=_now())
            return review_id, True

    def get_review(self, review_id: int) -> ReviewRecord | None:
        return self.reviews.get(review_id)

    def list_reviews(
        self, status: str | None = None, limit: int = 100, *, after_id: int = 0,
    ) -> list[ReviewRecord]:
        with self._lock:
            items = [
                r for r in self.reviews.values()
                if r.id > after_id and (status is None or r.status == status)
            ]
        return sorted(items, key=lambda r: r.id)[:limit]

    def set_review_ai(self, review_id: int, ai_status: str, ai_result: dict[str, Any] | None = None,
                      ai_error: str | None = None) -> None:
        with self._lock:
            review = self.reviews[review_id]
            review.ai_status, review.ai_result, review.ai_error = ai_status, ai_result, ai_error

    def decide_review(
        self, review_id: int, status: str, reviewer: str, reason: str,
        correlation_id: str | None = None, follow_up: NewJob | None = None,
    ) -> ReviewRecord | None:
        if status not in {"approved", "rejected"}:
            raise ValueError("review status must be approved or rejected")
        with self._lock:  # one step, like the transaction in PostgresStore
            review = self.reviews.get(review_id)
            if review is None or review.status != "pending":
                return None
            review.status, review.decided_by, review.decision_reason = status, reviewer, reason
            review.decided_at = _now()
            self.audit.append({"actor": reviewer, "action": f"review.{status}", "entity_id": str(review_id),
                               "correlation_id": correlation_id,
                               "details": {"order_id": review.order_external_id, "decision": status}})
            if follow_up is not None:
                self.enqueue_job(follow_up)
            return ReviewRecord(**vars(review))

    def record_review_note(self, review_id: int, note_id: int, created: bool,
                           *, hold_from: datetime | None = None) -> bool:
        with self._lock:
            review = self.reviews.get(review_id)
            if review is None or review.woo_note_id is not None or review.status not in ("approved", "rejected"):
                return False
            review.woo_note_id, review.woo_note_at = note_id, _now()
            order = self.orders.get(review.order_external_id)
            if order is not None and order.modified_at == hold_from and order.status in ("pending", "processing"):
                order.status = "on-hold"
                order.data["status"] = "on-hold"
            self.audit.append({"actor": "commerceflow", "action": "review.woo_note", "entity_id": str(review_id),
                               "correlation_id": None,
                               "details": {"order_id": review.order_external_id, "note_id": note_id,
                                           "created": created}})
            return True

    def request_review_ai(self, review_id: int, job: NewJob, *, retry_failed: bool = False) -> int | None:
        allowed = ("not_requested", "failed") if retry_failed else ("not_requested",)
        with self._lock:  # one step, like the transaction in PostgresStore
            review = self.reviews.get(review_id)
            if review is None or review.status != "pending" or review.ai_status not in allowed:
                return None
            review.ai_status, review.ai_error = "pending", None
            return self.enqueue_job(job)

    # --- jobs ---------------------------------------------------------------------------------
    def add_ticket(self, subject: str, body: str, order_external_id: int | None = None) -> int:
        with self._lock:
            ticket_id = next(self._ticket_ids)
            job = NewJob("triage_ticket", {"ticket_id": ticket_id}, dedupe_key=f"triage_ticket:{ticket_id}")
            if self.enqueue_job(job) is None:
                raise RuntimeError("ticket triage job was not enqueued")
            self.tickets[ticket_id] = TicketRecord(ticket_id, subject, body, order_external_id)
            return ticket_id

    def get_ticket(self, ticket_id: int) -> TicketRecord | None:
        with self._lock:
            return self.tickets.get(ticket_id)

    def list_tickets(self, *, status: str | None = None, before_id: int | None = None,
                     limit: int = 25) -> list[TicketRecord]:
        with self._lock:
            items = [t for t in self.tickets.values() if (status is None or t.status == status)
                     and (before_id is None or t.id < before_id)]
        return sorted(items, key=lambda t: t.id, reverse=True)[:limit]

    def set_ticket_triage(self, ticket_id: int, status: str, result: dict[str, Any] | None = None,
                          error: str | None = None) -> None:
        with self._lock:
            ticket = self.tickets[ticket_id]
            if ticket.status == "new":
                ticket.status, ticket.triage, ticket.triage_error = status, result, error

    def enqueue_job(self, job: NewJob, run_after: datetime | None = None) -> int | None:
        with self._lock:
            if job.dedupe_key and job.dedupe_key in self._dedupe:
                return None
            job_id = next(self._job_ids)
            self.jobs[job_id] = Job(id=job_id, kind=job.kind, payload=dict(job.payload), status="queued",
                                    attempts=0, max_attempts=job.max_attempts, run_after=run_after or _now(),
                                    created_at=_now())
            if job.dedupe_key:
                self._dedupe[job.dedupe_key] = job_id
            return job_id

    def claim_job(self, worker_id: str, now: datetime) -> Job | None:
        with self._lock:
            due = [j for j in self.jobs.values() if j.status == "queued" and j.run_after <= now]
            if not due:
                return None
            job = min(due, key=lambda j: (j.run_after, j.id))
            job.status, job.attempts = "running", job.attempts + 1
            job.locked_by, job.locked_at = worker_id, now
            return Job(**vars(job))  # a copy, like a row read from the database

    def _finish(self, job_id: int, status: str, outcome: str, duration_ms: int, error: str | None,
                run_after: datetime | None = None) -> None:
        job = self.jobs[job_id]
        job.status, job.locked_by, job.locked_at = status, None, None
        if error is not None:
            job.last_error = error
        if run_after is not None:
            job.run_after = run_after
        self.executions.append(ExecutionRecord(id=next(self._execution_ids), job_id=job_id, attempt=job.attempts,
                                               outcome=outcome, duration_ms=duration_ms, error=error,
                                               finished_at=_now()))

    def complete_job(self, job_id: int, duration_ms: int) -> None:
        with self._lock:
            self._finish(job_id, "done", "succeeded", duration_ms, None)

    def retry_job(self, job_id: int, run_after: datetime, error: str, duration_ms: int) -> None:
        with self._lock:
            self._finish(job_id, "queued", "retry", duration_ms, error, run_after)

    def kill_job(self, job_id: int, error: str, duration_ms: int) -> None:
        with self._lock:
            self._finish(job_id, "dead", "dead", duration_ms, error)

    def requeue_stale_jobs(self, now: datetime, lock_timeout: timedelta) -> int:
        with self._lock:
            count = 0
            for job in self.jobs.values():
                if job.status == "running" and job.locked_at is not None and job.locked_at < now - lock_timeout:
                    job.status = "dead" if job.attempts >= job.max_attempts else "queued"
                    job.locked_by, job.locked_at = None, None
                    job.last_error = "lock expired (worker crashed or hung)"
                    count += 1
            return count

    def get_job_by_dedupe_key(self, dedupe_key: str) -> Job | None:
        with self._lock:
            job_id = self._dedupe.get(dedupe_key)
            return Job(**vars(self.jobs[job_id])) if job_id is not None else None

    def requeue_dead_jobs(self, kind: str) -> int:
        with self._lock:
            dead = [j for j in self.jobs.values() if j.kind == kind and j.status == "dead"]
            for job in dead:
                job.status, job.attempts, job.run_after = "queued", 0, _now()
                job.locked_by, job.locked_at = None, None
            return len(dead)

    def get_job(self, job_id: int) -> Job | None:
        job = self.jobs.get(job_id)
        return Job(**vars(job)) if job else None

    def list_jobs(self, status: str | None = None, limit: int = 100) -> list[Job]:
        items = [Job(**vars(j)) for j in self.jobs.values() if status is None or j.status == status]
        return sorted(items, key=lambda j: j.id, reverse=True)[:limit]

    def list_executions(self, job_id: int | None = None, limit: int = 100) -> list[ExecutionRecord]:
        items = [e for e in self.executions if job_id is None or e.job_id == job_id]
        return sorted(items, key=lambda e: e.id, reverse=True)[:limit]

    # --- LLM usage ------------------------------------------------------------------------------
    def record_llm_call(self, record: LLMCallRecord) -> None:
        with self._lock:
            record.id, record.created_at = len(self.llm_calls) + 1, _now()
            self.llm_calls.append(record)

    def list_llm_calls(self, limit: int = 100) -> list[LLMCallRecord]:
        return list(reversed(self.llm_calls))[:limit]

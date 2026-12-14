"""Persistence contract.

The pipeline talks to a `Store`. Two implementations:
* `PostgresStore` — production; idempotency and locking are enforced by PostgreSQL.
* `InMemoryStore` — unit tests and evals; same behaviour, guarded by a lock.

Everything the pipeline needs is a method here, so business logic never contains SQL.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Protocol

from commerceflow.domain.models import NormalizedOrder
from commerceflow.domain.rules import RuleResult


@dataclass(frozen=True)
class EventRecord:
    event_id: str
    topic: str
    external_order_id: int | None
    delivery_id: str | None
    payload: dict[str, Any]


@dataclass(frozen=True)
class IngestOutcome:
    inserted: bool        # False -> we have seen this exact event before
    order_applied: bool   # False -> stored order is newer (out-of-order delivery)
    job_id: int | None = None  # the job enqueued with the event, if any


@dataclass
class StoredOrder:
    external_id: int
    status: str
    currency: str
    total: str
    modified_at: datetime
    data: dict[str, Any]
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class ReviewRecord:
    id: int
    order_external_id: int
    status: str                      # pending | approved | rejected
    flags: list[dict[str, Any]]
    ai_status: str = "not_requested"  # not_requested | pending | done | failed
    ai_result: dict[str, Any] | None = None
    ai_error: str | None = None
    decided_by: str | None = None
    decision_reason: str | None = None
    decided_at: datetime | None = None
    created_at: datetime | None = None
    woo_note_id: int | None = None     # the private WooCommerce order note that records the decision
    woo_note_at: datetime | None = None


@dataclass(frozen=True)
class NewJob:
    kind: str
    payload: dict[str, Any]
    dedupe_key: str | None = None
    max_attempts: int = 5


@dataclass
class Job:
    id: int
    kind: str
    payload: dict[str, Any]
    status: str          # queued | running | done | dead
    attempts: int        # attempts started so far (incremented when claimed)
    max_attempts: int
    run_after: datetime
    last_error: str | None = None
    locked_by: str | None = None
    locked_at: datetime | None = None
    created_at: datetime | None = None


@dataclass
class ExecutionRecord:
    id: int
    job_id: int
    attempt: int
    outcome: str         # succeeded | retry | dead
    duration_ms: int
    error: str | None
    finished_at: datetime


@dataclass
class LLMCallRecord:
    provider: str
    model: str
    purpose: str
    outcome: str                 # ok | <error class name>
    latency_ms: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_estimate: Decimal | None = None
    error: str | None = None
    id: int | None = None
    created_at: datetime | None = None


@dataclass
class TicketRecord:
    id: int
    subject: str
    body: str
    order_external_id: int | None
    status: str = "new"
    triage: dict[str, Any] | None = None
    triage_error: str | None = None


class Store(Protocol):
    def add_ticket(self, subject: str, body: str, order_external_id: int | None = None) -> int: ...

    def list_tickets(self, *, status: str | None = None, before_id: int | None = None,
                     limit: int = 25) -> list[TicketRecord]:
        """Newest first. before_id: only tickets with a smaller id (the next page)."""
        ...

    def list_orders(self, *, before_id: int | None = None, limit: int = 25) -> list[StoredOrder]:
        """Highest order number first. before_id: only orders with a smaller number (the next page)."""
        ...

    def get_ticket(self, ticket_id: int) -> TicketRecord | None: ...

    def set_ticket_triage(self, ticket_id: int, status: str, result: dict[str, Any] | None = None,
                          error: str | None = None) -> None: ...

    def ping(self) -> bool: ...

    # --- events + orders --------------------------------------------------------------------
    def ingest_order_event(self, event: EventRecord, order: NormalizedOrder,
                           job: NewJob | None = None) -> IngestOutcome:
        """One transaction: insert the event if new; if new, upsert the order unless we hold a newer
        version; if the order was applied and `job` is given, enqueue it."""
        ...

    def get_order(self, external_id: int) -> StoredOrder | None: ...

    def count_events(self) -> int: ...

    def list_order_ids(self) -> list[int]: ...

    # --- rules + review queue ---------------------------------------------------------------
    def save_rule_result(self, external_id: int, result: RuleResult) -> None: ...

    def open_review(self, external_id: int, flags: list[dict[str, Any]]) -> tuple[int, bool]:
        """Create the pending review for an order, or update the existing one. Returns (id, created)."""
        ...

    def get_review(self, review_id: int) -> ReviewRecord | None: ...

    def list_reviews(
        self, status: str | None = None, limit: int = 100, *, after_id: int = 0,
    ) -> list[ReviewRecord]: ...

    def set_review_ai(self, review_id: int, ai_status: str, ai_result: dict[str, Any] | None = None,
                      ai_error: str | None = None) -> None: ...

    def request_review_ai(self, review_id: int, job: NewJob, *, retry_failed: bool = False) -> int | None:
        """Mark the review's AI suggestion 'pending' AND store `job`, in one step. Only a pending review whose
        ai_status is 'not_requested' (or 'failed', with retry_failed) qualifies; otherwise returns None."""
        ...

    # --- jobs ---------------------------------------------------------------------------------
    def enqueue_job(self, job: NewJob, run_after: datetime | None = None) -> int | None:
        """Returns the job id, or None if a job with the same dedupe_key already exists."""
        ...

    def claim_job(self, worker_id: str, now: datetime) -> Job | None:
        """Atomically take the next due job (queued, run_after <= now), mark it running, attempts += 1."""
        ...

    def complete_job(self, job_id: int, duration_ms: int) -> None: ...

    def retry_job(self, job_id: int, run_after: datetime, error: str, duration_ms: int) -> None: ...

    def kill_job(self, job_id: int, error: str, duration_ms: int) -> None:
        """Dead-letter: stop retrying, keep the job and its error for a human to look at."""
        ...

    def requeue_stale_jobs(self, now: datetime, lock_timeout: timedelta) -> int:
        """Jobs stuck in 'running' (worker crashed) go back to the queue, or to 'dead' if out of attempts."""
        ...

    def get_job(self, job_id: int) -> Job | None: ...

    def get_job_by_dedupe_key(self, dedupe_key: str) -> Job | None: ...

    def requeue_dead_jobs(self, kind: str) -> int:
        """Gives dead jobs of one kind a fresh set of attempts, e.g. after an outage. Returns how many."""
        ...

    def record_review_note(self, review_id: int, note_id: int, created: bool,
                           *, hold_from: datetime | None = None) -> bool:
        """Stores the WooCommerce note id and audits it, once. False if it was already recorded."""
        ...

    def list_jobs(self, status: str | None = None, limit: int = 100) -> list[Job]: ...

    def list_executions(self, job_id: int | None = None, limit: int = 100) -> list[ExecutionRecord]: ...

    # --- LLM usage ------------------------------------------------------------------------------
    def record_llm_call(self, record: LLMCallRecord) -> None: ...

    def list_llm_calls(self, limit: int = 100) -> list[LLMCallRecord]: ...

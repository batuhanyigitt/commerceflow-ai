"""Persistence contract.

The pipeline talks to a `Store`. Two implementations:
* `PostgresStore` — production; idempotency and locking are enforced by PostgreSQL.
* `InMemoryStore` — unit tests and evals; same behaviour, guarded by a lock.

Everything the pipeline needs is a method here, so business logic never contains SQL.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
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


class Store(Protocol):
    def ping(self) -> bool: ...

    def ingest_order_event(self, event: EventRecord, order: NormalizedOrder) -> IngestOutcome:
        """Atomically: insert the event if new; if new, upsert the order unless we hold a newer version."""
        ...

    def get_order(self, external_id: int) -> StoredOrder | None: ...

    def count_events(self) -> int: ...

    def list_order_ids(self) -> list[int]: ...

    # --- day 9: rules + review queue -------------------------------------------------------
    def save_rule_result(self, external_id: int, result: RuleResult) -> None: ...

    def open_review(self, external_id: int, flags: list[dict[str, Any]]) -> tuple[int, bool]:
        """Create the pending review for an order, or update the existing one. Returns (id, created)."""
        ...

    def get_review(self, review_id: int) -> ReviewRecord | None: ...

    def list_reviews(self, status: str | None = None, limit: int = 100) -> list[ReviewRecord]: ...

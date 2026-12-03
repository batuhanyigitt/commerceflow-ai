"""In-memory Store for tests and evals. Mirrors PostgresStore semantics, protected by one lock."""

from __future__ import annotations

import itertools
import threading
from datetime import UTC, datetime
from typing import Any

from commerceflow.domain.models import NormalizedOrder
from commerceflow.domain.rules import RuleResult
from commerceflow.store.base import EventRecord, IngestOutcome, ReviewRecord, StoredOrder


class InMemoryStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.events: dict[str, EventRecord] = {}
        self.orders: dict[int, StoredOrder] = {}
        self.reviews: dict[int, ReviewRecord] = {}
        self._review_ids = itertools.count(1)

    def ping(self) -> bool:
        return True

    def ingest_order_event(self, event: EventRecord, order: NormalizedOrder) -> IngestOutcome:
        with self._lock:  # the "transaction"
            if event.event_id in self.events:
                return IngestOutcome(inserted=False, order_applied=False)
            self.events[event.event_id] = event
            applied = self._upsert_order(order)
            return IngestOutcome(inserted=True, order_applied=applied)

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

    # --- day 9 ---------------------------------------------------------------------------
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
                                                   flags=flags, created_at=datetime.now(UTC))
            return review_id, True

    def get_review(self, review_id: int) -> ReviewRecord | None:
        return self.reviews.get(review_id)

    def list_reviews(self, status: str | None = None, limit: int = 100) -> list[ReviewRecord]:
        items = [r for r in self.reviews.values() if status is None or r.status == status]
        return sorted(items, key=lambda r: r.id)[:limit]

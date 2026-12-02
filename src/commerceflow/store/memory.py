"""In-memory Store for tests and evals. Mirrors PostgresStore semantics, protected by one lock."""

from __future__ import annotations

import threading
from typing import Any

from commerceflow.domain.models import NormalizedOrder
from commerceflow.store.base import EventRecord, IngestOutcome, StoredOrder


class InMemoryStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.events: dict[str, EventRecord] = {}
        self.orders: dict[int, StoredOrder] = {}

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

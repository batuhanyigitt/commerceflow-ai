"""PostgreSQL Store (psycopg 3 + connection pool).

The SQL lives in module-level constants so you can read it, paste it into psql and see what happens.
Idempotency is enforced by the UNIQUE constraint on events.event_id, not by Python code:
two concurrent requests with the same event can both reach the INSERT; only one row survives.
"""

from __future__ import annotations

from typing import Any

from psycopg import Connection
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from commerceflow.domain.models import NormalizedOrder
from commerceflow.domain.rules import RuleResult
from commerceflow.store.base import EventRecord, IngestOutcome, ReviewRecord, StoredOrder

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
                    decided_by, decision_reason, decided_at, created_at"""
SELECT_REVIEW = f"SELECT {REVIEW_COLUMNS} FROM reviews WHERE id = %(id)s"
LIST_REVIEWS = f"""
SELECT {REVIEW_COLUMNS} FROM reviews
WHERE (%(status)s::text IS NULL OR status = %(status)s)
ORDER BY id LIMIT %(limit)s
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

    def ingest_order_event(self, event: EventRecord, order: NormalizedOrder) -> IngestOutcome:
        # One transaction: either the event AND the order change are saved, or neither is.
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
            applied = conn.execute(UPSERT_ORDER, self._order_params(order)).fetchone()
            return IngestOutcome(inserted=True, order_applied=applied is not None)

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

    def list_order_ids(self) -> list[int]:
        with self.pool.connection() as conn:
            rows = conn.execute("SELECT external_id FROM orders ORDER BY external_id").fetchall()
        return [int(r["external_id"]) for r in rows]

    # --- day 9: rules + review queue -------------------------------------------------------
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

    def list_reviews(self, status: str | None = None, limit: int = 100) -> list[ReviewRecord]:
        with self.pool.connection() as conn:
            rows = conn.execute(LIST_REVIEWS, {"status": status, "limit": limit}).fetchall()
        return [ReviewRecord(**r) for r in rows]

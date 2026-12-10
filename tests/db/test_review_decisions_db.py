import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from psycopg.errors import NotNullViolation

from commerceflow.db.migrate import apply
from commerceflow.pipeline import IngestStatus, ingest_order_payload
from commerceflow.review.decisions import ReviewConflict, decide
from commerceflow.store import postgres
from commerceflow.store.postgres import PostgresStore

pytestmark = pytest.mark.db


@pytest.fixture
def review_store():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set")

    store = PostgresStore(url)
    try:
        with store.pool.connection() as conn:
            if not conn.info.dbname.endswith("_test"):
                pytest.fail("TEST_DATABASE_URL must point to a *_test database")
        apply(url)
        yield store
    finally:
        store.close()


@pytest.fixture
def pending_review_id(review_store, order_payloads):
    order_id = uuid4().int % (10**12) + 10**12
    payload = {**order_payloads[1001], "id": order_id}
    assert ingest_order_payload(review_store, "order.created", payload).status == IngestStatus.ACCEPTED
    review_id, created = review_store.open_review(order_id, [{"code": "HIGH_VALUE"}])
    assert created
    return review_id


def test_concurrent_decisions_create_one_audit_event(review_store, pending_review_id):
    ready = Barrier(2, timeout=5)

    def try_decide(decision, actor):
        ready.wait()
        try:
            return decide(review_store, pending_review_id, decision, actor, "Sipariş incelendi.")
        except ReviewConflict:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        approval = pool.submit(try_decide, "approve", "operator-a")
        rejection = pool.submit(try_decide, "reject", "operator-b")
        winners = [record for future in (approval, rejection) if (record := future.result()) is not None]

    assert len(winners) == 1
    winner = winners[0]
    with review_store.pool.connection() as conn:
        rows = conn.execute(
            "SELECT actor, action FROM audit_log WHERE entity_type = 'review' AND entity_id = %s",
            (str(pending_review_id),),
        ).fetchall()

    assert rows == [{"actor": winner.decided_by, "action": f"review.{winner.status}"}]
    persisted = review_store.get_review(pending_review_id)
    assert persisted is not None
    assert persisted.status == winner.status


def test_decision_rolls_back_when_audit_insert_fails(review_store, pending_review_id, monkeypatch):
    invalid_sql = postgres.INSERT_REVIEW_AUDIT.replace("%(details)s", "NULL")
    monkeypatch.setattr(postgres, "INSERT_REVIEW_AUDIT", invalid_sql)

    with pytest.raises(NotNullViolation):
        decide(review_store, pending_review_id, "approve", "operator-a", "Sipariş incelendi.")

    review = review_store.get_review(pending_review_id)
    assert review is not None
    assert review.status == "pending"
    assert review.decided_by is None
    assert review.decision_reason is None
    assert review.decided_at is None

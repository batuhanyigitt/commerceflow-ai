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


def note_job_row(store, review_id):
    with store.pool.connection() as conn:
        return conn.execute("SELECT kind, payload, status FROM jobs WHERE dedupe_key = %s",
                            (f"woo_review_note:{review_id}",)).fetchone()


def note_audit_rows(store, review_id):
    with store.pool.connection() as conn:
        return conn.execute(
            "SELECT actor, details FROM audit_log WHERE entity_id = %s AND action = 'review.woo_note'",
            (str(review_id),),
        ).fetchall()


def test_the_note_job_is_stored_with_the_decision(review_store, pending_review_id):
    decide(review_store, pending_review_id, "reject", "operator-a", "Adres tutmuyor.", write_to_woo=True)
    row = note_job_row(review_store, pending_review_id)
    assert row == {"kind": "woo_review_note",
                   "payload": {"review_id": pending_review_id, "hold_order": True}, "status": "queued"}


def test_without_notes_the_decision_queues_nothing(review_store, pending_review_id):
    decide(review_store, pending_review_id, "approve", "operator-a", "Sipariş incelendi.")
    assert note_job_row(review_store, pending_review_id) is None


def test_a_failed_job_insert_rolls_back_the_decision(review_store, pending_review_id, monkeypatch):
    monkeypatch.setattr(postgres, "INSERT_JOB", postgres.INSERT_JOB.replace("%(kind)s", "NULL"))
    with pytest.raises(NotNullViolation):
        decide(review_store, pending_review_id, "reject", "operator-a", "Adres tutmuyor.", write_to_woo=True)
    review = review_store.get_review(pending_review_id)
    assert review is not None and review.status == "pending"


def test_a_note_is_recorded_and_audited_once(review_store, pending_review_id):
    assert review_store.record_review_note(pending_review_id, 905, True) is False  # not decided yet
    decide(review_store, pending_review_id, "reject", "operator-a", "Adres tutmuyor.", write_to_woo=True)

    assert review_store.record_review_note(pending_review_id, 905, True) is True
    assert review_store.record_review_note(pending_review_id, 905, False) is False

    review = review_store.get_review(pending_review_id)
    assert review is not None and review.woo_note_id == 905 and review.woo_note_at is not None
    rows = note_audit_rows(review_store, pending_review_id)
    assert len(rows) == 1 and rows[0]["actor"] == "commerceflow"
    assert rows[0]["details"]["note_id"] == 905 and rows[0]["details"]["created"] is True


def test_dead_note_jobs_can_be_queued_again(review_store, pending_review_id):
    decide(review_store, pending_review_id, "reject", "operator-a", "Adres tutmuyor.", write_to_woo=True)
    job = review_store.get_job_by_dedupe_key(f"woo_review_note:{pending_review_id}")
    assert job is not None
    with review_store.pool.connection() as conn:
        conn.execute("UPDATE jobs SET status = 'dead', attempts = 10 WHERE id = %s", (job.id,))

    assert review_store.requeue_dead_jobs("woo_review_note") >= 1
    again = review_store.get_job(job.id)
    assert again is not None and (again.status, again.attempts) == ("queued", 0)

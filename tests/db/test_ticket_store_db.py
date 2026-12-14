import os
from uuid import uuid4

import pytest
from psycopg.errors import CheckViolation

from commerceflow.db.migrate import apply
from commerceflow.store.postgres import PostgresStore

pytestmark = pytest.mark.db


@pytest.fixture
def ticket_store():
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


def test_ticket_and_triage_job_are_written_together(ticket_store):
    ticket_id = ticket_store.add_ticket("Delivery delay", "My order has not arrived.")
    ticket = ticket_store.get_ticket(ticket_id)
    assert ticket is not None
    assert ticket.status == "new"

    with ticket_store.pool.connection() as conn:
        job = conn.execute(
            "SELECT kind, payload FROM jobs WHERE dedupe_key = %s",
            (f"triage_ticket:{ticket_id}",),
        ).fetchone()

    assert job is not None
    assert job["kind"] == "triage_ticket"
    assert job["payload"] == {"ticket_id": ticket_id}


def test_ticket_rolls_back_if_job_insert_fails(ticket_store, monkeypatch):
    subject = f"Rollback check {uuid4()}"
    original_job_params = ticket_store._job_params

    def invalid_job_params(job, run_after):
        return {**original_job_params(job, run_after), "max_attempts": 0}

    monkeypatch.setattr(ticket_store, "_job_params", invalid_job_params)

    with pytest.raises(CheckViolation):
        ticket_store.add_ticket(subject, "Synthetic ticket for rollback check.")

    with ticket_store.pool.connection() as conn:
        row = conn.execute("SELECT id FROM tickets WHERE subject = %s", (subject,)).fetchone()

    assert row is None


def test_tickets_are_listed_newest_first_with_a_cursor(ticket_store):
    marker = uuid4().hex[:8]
    ids = [ticket_store.add_ticket(f"List {marker} {n}", "Body") for n in range(3)]
    ticket_store.set_ticket_triage(ids[1], "triaged", {"category": "other"})

    page = ticket_store.list_tickets(before_id=ids[-1] + 1, limit=3)
    assert [t.id for t in page] == ids[::-1]
    assert [t.id for t in ticket_store.list_tickets(before_id=ids[-1], limit=2)] == [ids[1], ids[0]]
    triaged = ticket_store.list_tickets(status="triaged", before_id=ids[-1] + 1, limit=1)
    assert [(t.id, t.triage) for t in triaged] == [(ids[1], {"category": "other"})]


def test_orders_are_listed_by_number_with_a_cursor(ticket_store, order_payloads):
    from commerceflow.pipeline import ingest_order_payload

    for order_id in (1039, 1040):
        ingest_order_payload(ticket_store, "order.updated", order_payloads[order_id])
    assert [o.external_id for o in ticket_store.list_orders(before_id=1041, limit=2)] == [1040, 1039]
    assert ticket_store.list_orders(before_id=1040, limit=1)[0].external_id == 1039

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

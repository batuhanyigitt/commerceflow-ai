"""The job queue on a real PostgreSQL: same contract as tests/test_job_store.py, plus real concurrency.

Runs only against a database whose name ends with "_test" (TEST_DATABASE_URL, see `make test-db`).
"""

import os
import threading
from datetime import UTC, datetime, timedelta

import pytest

pytest.importorskip("psycopg")
pytest.importorskip("psycopg_pool")
pytestmark = pytest.mark.db

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "")
if not TEST_DATABASE_URL:
    pytest.skip("TEST_DATABASE_URL not set", allow_module_level=True)

from commerceflow.db.migrate import apply  # noqa: E402
from commerceflow.domain.normalize import normalize_payload  # noqa: E402
from commerceflow.store.base import EventRecord, NewJob  # noqa: E402
from commerceflow.store.postgres import PostgresStore  # noqa: E402

NOW = datetime(2026, 12, 11, 9, 0, tzinfo=UTC)


@pytest.fixture
def store():
    s = PostgresStore(TEST_DATABASE_URL, min_size=10, max_size=12)
    s.pool.wait()
    with s.pool.connection() as conn:
        dbname = conn.info.dbname
    if not dbname.endswith("_test"):
        s.close()
        pytest.fail(f"refusing to TRUNCATE {dbname!r}: TEST_DATABASE_URL must point to a *_test database")
    apply(TEST_DATABASE_URL)
    with s.pool.connection() as conn:
        conn.execute("TRUNCATE events, orders, reviews, jobs, executions RESTART IDENTITY CASCADE")
    yield s
    s.close()


def test_event_and_job_are_written_together(store, order_payloads):
    payload = order_payloads[1026]
    order = normalize_payload(payload)
    event = EventRecord("e1", "order.updated", 1026, None, payload)
    job = NewJob("process_order", {"external_id": 1026}, dedupe_key="process_order:e1")
    first = store.ingest_order_event(event, order, job)
    again = store.ingest_order_event(event, order, job)
    assert first.job_id is not None and again.job_id is None
    assert [j.payload for j in store.list_jobs()] == [{"external_id": 1026}]


def test_ten_workers_never_take_the_same_job(store):
    for n in range(30):
        store.enqueue_job(NewJob("work", {"n": n}), run_after=NOW)
    barrier = threading.Barrier(10)
    claimed: list[int] = []

    def worker(name):
        barrier.wait()  # all ten start polling at the same moment
        while (job := store.claim_job(name, NOW)) is not None:
            claimed.append(job.id)

    threads = [threading.Thread(target=worker, args=(f"w{i}",)) for i in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(claimed) == 30 and len(set(claimed)) == 30  # every job taken exactly once
    assert store.list_jobs("queued") == []


def test_jobs_are_claimed_in_due_order_and_not_before(store):
    later = store.enqueue_job(NewJob("later", {}), run_after=NOW + timedelta(minutes=5))
    first = store.enqueue_job(NewJob("now", {}), run_after=NOW)
    job = store.claim_job("w1", NOW)
    assert (job.id, job.status, job.attempts) == (first, "running", 1)
    assert store.claim_job("w1", NOW) is None
    assert store.claim_job("w1", NOW + timedelta(minutes=5)).id == later


def test_retry_then_dead_letter_with_an_execution_per_attempt(store):
    job_id = store.enqueue_job(NewJob("x", {}, max_attempts=2), run_after=NOW)
    store.claim_job("w1", NOW)
    store.retry_job(job_id, NOW + timedelta(seconds=30), "transient: HTTP 503", 12)
    assert store.claim_job("w1", NOW) is None
    assert store.claim_job("w1", NOW + timedelta(seconds=30)).attempts == 2
    store.kill_job(job_id, "gave up after 2 attempts", 7)
    dead = store.get_job(job_id)
    assert (dead.status, dead.last_error) == ("dead", "gave up after 2 attempts")
    assert [(e.attempt, e.outcome) for e in reversed(store.list_executions(job_id))] == [(1, "retry"), (2, "dead")]


def test_a_crashed_workers_job_goes_back_to_the_queue(store):
    job_id = store.enqueue_job(NewJob("x", {}), run_after=NOW)
    store.claim_job("crashed-worker", NOW)
    assert store.requeue_stale_jobs(NOW + timedelta(minutes=4), timedelta(minutes=5)) == 0
    assert store.requeue_stale_jobs(NOW + timedelta(minutes=6), timedelta(minutes=5)) == 1
    assert store.get_job(job_id).status == "queued"
    assert store.claim_job("w2", NOW + timedelta(minutes=6)).attempts == 2


def test_dedupe_key_prevents_a_second_job(store):
    assert store.enqueue_job(NewJob("x", {}, dedupe_key="k1")) is not None
    assert store.enqueue_job(NewJob("x", {}, dedupe_key="k1")) is None

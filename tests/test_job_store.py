"""The job queue contract, on the in-memory store. tests/db/test_job_queue_db.py runs the same on PostgreSQL."""

import copy
from datetime import UTC, datetime, timedelta

from commerceflow.domain.normalize import normalize_payload
from commerceflow.store.base import EventRecord, NewJob
from commerceflow.store.memory import InMemoryStore

NOW = datetime(2026, 12, 11, 9, 0, tzinfo=UTC)


def ingest_with_job(store, payload, event_id):
    order = normalize_payload(payload)
    event = EventRecord(event_id, "order.updated", order.external_id, None, payload)
    job = NewJob("process_order", {"external_id": order.external_id}, dedupe_key=f"process_order:{event_id}")
    return store.ingest_order_event(event, order, job)


def test_event_and_job_are_written_together(order_payloads):
    store = InMemoryStore()
    first = ingest_with_job(store, order_payloads[1026], "e1")
    again = ingest_with_job(store, order_payloads[1026], "e1")
    assert first.job_id is not None and again.job_id is None  # a duplicate event brings no second job
    assert [j.kind for j in store.list_jobs()] == ["process_order"]


def test_an_older_state_gets_no_job(order_payloads):
    store = InMemoryStore()
    newer = copy.deepcopy(order_payloads[1001])
    newer["date_modified_gmt"] = "2026-12-03T10:00:00"
    assert ingest_with_job(store, newer, "new").job_id is not None
    late = ingest_with_job(store, order_payloads[1001], "old")  # stored for audit, nothing to process
    assert late.inserted and not late.order_applied and late.job_id is None


def test_jobs_are_claimed_in_due_order_and_not_before():
    store = InMemoryStore()
    later = store.enqueue_job(NewJob("later", {}), run_after=NOW + timedelta(minutes=5))
    first = store.enqueue_job(NewJob("now", {}), run_after=NOW)
    job = store.claim_job("w1", NOW)
    assert (job.id, job.status, job.attempts) == (first, "running", 1)
    assert store.claim_job("w1", NOW) is None                       # `later` is not due yet
    assert store.claim_job("w1", NOW + timedelta(minutes=5)).id == later


def test_retry_then_dead_letter_with_an_execution_per_attempt():
    store = InMemoryStore()
    job_id = store.enqueue_job(NewJob("x", {}, max_attempts=2), run_after=NOW)
    store.claim_job("w1", NOW)
    store.retry_job(job_id, NOW + timedelta(seconds=30), "transient: HTTP 503", 12)
    assert store.claim_job("w1", NOW) is None                       # backoff is respected
    assert store.claim_job("w1", NOW + timedelta(seconds=30)).attempts == 2
    store.kill_job(job_id, "gave up after 2 attempts", 7)
    dead = store.get_job(job_id)
    assert (dead.status, dead.last_error) == ("dead", "gave up after 2 attempts")
    assert [(e.attempt, e.outcome) for e in reversed(store.list_executions(job_id))] == [(1, "retry"), (2, "dead")]


def test_a_crashed_workers_job_goes_back_to_the_queue():
    store = InMemoryStore()
    job_id = store.enqueue_job(NewJob("x", {}), run_after=NOW)
    store.claim_job("crashed-worker", NOW)
    assert store.requeue_stale_jobs(NOW + timedelta(minutes=4), timedelta(minutes=5)) == 0  # still within lock
    assert store.requeue_stale_jobs(NOW + timedelta(minutes=6), timedelta(minutes=5)) == 1
    assert store.get_job(job_id).status == "queued"
    assert store.claim_job("w2", NOW + timedelta(minutes=6)).attempts == 2


def test_dedupe_key_prevents_a_second_job():
    store = InMemoryStore()
    assert store.enqueue_job(NewJob("x", {}, dedupe_key="k1")) is not None
    assert store.enqueue_job(NewJob("x", {}, dedupe_key="k1")) is None

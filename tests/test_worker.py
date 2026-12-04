"""Worker mechanics with fake handlers and a fake clock: no sleeping, no database."""

import random
from datetime import UTC, datetime, timedelta

from commerceflow.jobs.retry import PermanentError, RetryPolicy, TransientError
from commerceflow.jobs.worker import Worker
from commerceflow.pipeline import build_handlers
from commerceflow.store.base import NewJob
from commerceflow.store.memory import InMemoryStore


class FakeClock:
    """The worker asks this for 'now'. Tests move time forward by hand."""

    def __init__(self) -> None:
        self.now = datetime(2026, 12, 11, 9, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def make_worker(store, handlers, clock):
    return Worker(store, handlers, policy=RetryPolicy(max_attempts=3, base_delay=1, max_delay=10),
                  worker_id="w1", clock=clock, rng=random.Random(0))


def test_transient_failure_is_retried_then_succeeds():
    store, clock = InMemoryStore(), FakeClock()
    store.enqueue_job(NewJob("flaky", {}), run_after=clock.now)
    failures = [TransientError("HTTP 503"), TransientError("timeout")]

    def flaky(_payload):
        if failures:
            raise failures.pop(0)

    worker = make_worker(store, {"flaky": flaky}, clock)
    first = worker.run_once()
    assert first.outcome == "retry"
    assert worker.run_once() is None            # not due yet: the backoff is respected
    clock.advance(first.retry_in_s + 0.001)
    assert worker.run_once().outcome == "retry"
    clock.advance(60)
    assert worker.run_once().outcome == "succeeded"
    job = store.list_jobs()[0]
    assert job.status == "done" and job.attempts == 3
    assert [e.outcome for e in reversed(store.list_executions())] == ["retry", "retry", "succeeded"]


def test_persistent_failure_ends_in_dead_letter():
    store, clock = InMemoryStore(), FakeClock()
    store.enqueue_job(NewJob("broken", {}, max_attempts=3), run_after=clock.now)

    def broken(_payload):
        raise TransientError("still down")

    worker = make_worker(store, {"broken": broken}, clock)
    outcomes = []
    for _ in range(3):
        outcomes.append(worker.run_once().outcome)
        clock.advance(60)
    assert outcomes == ["retry", "retry", "dead"]
    job = store.list_jobs()[0]
    assert job.status == "dead"
    assert "gave up after 3 attempts" in job.last_error


def test_permanent_error_goes_straight_to_dead_letter():
    store, clock = InMemoryStore(), FakeClock()
    store.enqueue_job(NewJob("bad", {}), run_after=clock.now)

    def bad(_payload):
        raise PermanentError("invalid order data")

    assert make_worker(store, {"bad": bad}, clock).run_once().outcome == "dead"
    assert store.list_jobs()[0].attempts == 1  # no second try


def test_unknown_job_kind_is_dead():
    store, clock = InMemoryStore(), FakeClock()
    store.enqueue_job(NewJob("mystery", {}), run_after=clock.now)
    assert make_worker(store, {}, clock).run_once().outcome == "dead"


def test_malformed_process_order_job_is_dead_at_once():
    store, clock = InMemoryStore(), FakeClock()
    store.enqueue_job(NewJob("process_order", {}), run_after=clock.now)  # no external_id
    outcome = make_worker(store, build_handlers(store), clock).run_once()
    assert outcome.outcome == "dead" and "bad job payload" in outcome.error


def test_crashed_worker_job_is_requeued_not_lost():
    store, clock = InMemoryStore(), FakeClock()
    store.enqueue_job(NewJob("work", {}), run_after=clock.now)
    done = []

    assert store.claim_job("w-crashed", clock.now) is not None  # a worker takes the job and dies
    assert make_worker(store, {"work": done.append}, clock).run_once() is None  # locked: invisible

    clock.advance(301)
    assert store.requeue_stale_jobs(clock.now, timedelta(minutes=5)) == 1
    assert make_worker(store, {"work": done.append}, clock).run_once().outcome == "succeeded"
    assert len(done) == 1

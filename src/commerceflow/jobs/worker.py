"""The worker: claim a job, run its handler, record the outcome. Repeat.

Outcome rules
* handler returns          -> done
* TransientError           -> retry later (backoff + jitter) until max_attempts, then dead
* PermanentError           -> dead immediately (retrying would fail the same way)
* any other exception      -> treated like transient (it might be an infra hiccup), still bounded
* unknown job kind         -> dead

A crashed worker leaves jobs in 'running'. `requeue_stale_jobs` returns them to the queue after a
lock timeout, so work is not lost — which also means handlers must be safe to run twice (idempotent).
"""

from __future__ import annotations

import logging
import random
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from commerceflow.jobs.retry import PermanentError, RetryPolicy, TransientError
from commerceflow.store.base import Store

log = logging.getLogger("commerceflow.worker")

Handler = Callable[[dict[str, Any]], None]


def utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class JobOutcome:
    job_id: int
    kind: str
    outcome: str       # succeeded | retry | dead
    attempt: int
    error: str | None = None
    retry_in_s: float | None = None


class Worker:
    def __init__(
        self,
        store: Store,
        handlers: dict[str, Handler],
        *,
        policy: RetryPolicy | None = None,
        worker_id: str | None = None,
        clock: Callable[[], datetime] = utcnow,
        rng: random.Random | None = None,
        lock_timeout: timedelta = timedelta(minutes=5),
    ) -> None:
        self.store = store
        self.handlers = handlers
        self.policy = policy or RetryPolicy()
        self.worker_id = worker_id or f"{socket.gethostname()}-{threading.get_ident()}"
        self.clock = clock
        self.rng = rng or random.Random()
        self.lock_timeout = lock_timeout

    def run_once(self) -> JobOutcome | None:
        now = self.clock()
        job = self.store.claim_job(self.worker_id, now)
        if job is None:
            return None
        started = time.monotonic()

        def elapsed_ms() -> int:
            return int((time.monotonic() - started) * 1000)

        handler = self.handlers.get(job.kind)
        if handler is None:
            error = f"no handler for job kind '{job.kind}'"
            self.store.kill_job(job.id, error, elapsed_ms())
            return JobOutcome(job.id, job.kind, "dead", job.attempts, error)

        try:
            handler(job.payload)
        except PermanentError as exc:
            error = f"permanent: {exc}"
            self.store.kill_job(job.id, error, elapsed_ms())
            log.error("job %s (%s) dead: %s", job.id, job.kind, error)
            return JobOutcome(job.id, job.kind, "dead", job.attempts, error)
        except Exception as exc:
            transient = isinstance(exc, TransientError)
            error = f"{'transient' if transient else 'unexpected'}: {type(exc).__name__}: {exc}"[:1000]
            if job.attempts >= job.max_attempts:
                self.store.kill_job(job.id, f"gave up after {job.attempts} attempts; last error {error}",
                                    elapsed_ms())
                log.error("job %s (%s) dead after %s attempts", job.id, job.kind, job.attempts)
                return JobOutcome(job.id, job.kind, "dead", job.attempts, error)
            retry_after = exc.retry_after if isinstance(exc, TransientError) else None
            wait = retry_after if retry_after is not None else self.policy.delay(job.attempts, self.rng)
            self.store.retry_job(job.id, now + timedelta(seconds=wait), error, elapsed_ms())
            log.warning("job %s (%s) attempt %s failed, retry in %.1fs: %s", job.id, job.kind, job.attempts,
                        wait, error)
            return JobOutcome(job.id, job.kind, "retry", job.attempts, error, wait)

        self.store.complete_job(job.id, elapsed_ms())
        return JobOutcome(job.id, job.kind, "succeeded", job.attempts)

    def run_forever(self, stop: threading.Event, idle_sleep: float = 1.0) -> None:
        log.info("worker %s started (handlers: %s)", self.worker_id, sorted(self.handlers))
        last_sweep = 0.0
        while not stop.is_set():
            if time.monotonic() - last_sweep > 30:
                requeued = self.store.requeue_stale_jobs(self.clock(), self.lock_timeout)
                if requeued:
                    log.warning("requeued %s stale job(s)", requeued)
                last_sweep = time.monotonic()
            if self.run_once() is None:
                stop.wait(idle_sleep)
        log.info("worker %s stopped", self.worker_id)


def run_until_idle(worker: Worker, max_jobs: int = 10_000) -> list[JobOutcome]:
    """Process jobs until none are due. Used by tests, evals and the demo command."""
    outcomes: list[JobOutcome] = []
    for _ in range(max_jobs):
        outcome = worker.run_once()
        if outcome is None:
            break
        outcomes.append(outcome)
    return outcomes

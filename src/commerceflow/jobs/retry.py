"""Failure classification and retry policy, shared by the worker and outbound clients.

Two kinds of failure:
* TransientError — might work if we try again later: timeouts, connection resets, 429, 5xx.
* PermanentError — will fail the same way every time: 400/401/403/404, invalid data, a bug in the payload.

Retries are BOUNDED (max_attempts) and use exponential backoff with FULL JITTER:
    delay = random(0, min(max_delay, base * 2^(attempt-1)))
Jitter spreads retries out so a recovering service is not hit by every client at the same second.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from dataclasses import dataclass


class TransientError(Exception):
    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class PermanentError(Exception):
    pass


TRANSIENT_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504})


def is_transient_status(status: int) -> bool:
    return status in TRANSIENT_STATUSES


def parse_retry_after(value: str | None, cap: float = 300.0) -> float | None:
    """Retry-After in seconds (we ignore the HTTP-date form)."""
    if not value:
        return None
    try:
        return min(max(float(value), 0.0), cap)
    except ValueError:
        return None


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 5
    base_delay: float = 2.0
    max_delay: float = 300.0

    def delay(self, attempt: int, rng: random.Random | None = None) -> float:
        """Delay before the next try, after `attempt` failed attempts (attempt >= 1)."""
        ceiling = min(self.max_delay, self.base_delay * (2 ** (attempt - 1)))
        return (rng or random).uniform(0, ceiling)


def call_with_retries[T](
    fn: Callable[[], T],
    policy: RetryPolicy,
    *,
    sleep: Callable[[float], None] = time.sleep,
    rng: random.Random | None = None,
    on_retry: Callable[[int, Exception, float], None] | None = None,
) -> T:
    """Run fn; retry TransientError up to policy.max_attempts. PermanentError and others propagate."""
    attempt = 0
    while True:
        attempt += 1
        try:
            return fn()
        except TransientError as exc:
            if attempt >= policy.max_attempts:
                raise
            wait = exc.retry_after if exc.retry_after is not None else policy.delay(attempt, rng)
            if on_retry:
                on_retry(attempt, exc, wait)
            sleep(wait)

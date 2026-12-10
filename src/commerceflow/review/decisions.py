"""Validate operator review decisions before handing them to persistence."""

from typing import Protocol

from commerceflow.store.base import ReviewRecord


class DecisionError(ValueError):
    """The review decision input is invalid."""


class ReviewConflict(Exception):
    """The review is missing or already decided."""


class DecisionStore(Protocol):
    def decide_review(
        self, review_id: int, status: str, reviewer: str, reason: str,
        correlation_id: str | None = None,
    ) -> ReviewRecord | None: ...


def decide(
    store: DecisionStore, review_id: int, decision: str, reviewer: str, reason: str,
    correlation_id: str | None = None,
) -> ReviewRecord:
    if review_id <= 0:
        raise DecisionError("review_id must be positive")

    statuses = {"approve": "approved", "reject": "rejected"}
    if decision not in statuses:
        raise DecisionError("decision must be 'approve' or 'reject'")

    reviewer, reason = reviewer.strip(), reason.strip()
    if not 1 <= len(reviewer) <= 120:
        raise DecisionError("reviewer must be between 1 and 120 characters")
    if not 5 <= len(reason) <= 1000:
        raise DecisionError("reason must be between 5 and 1000 characters")
    if correlation_id is not None and not 1 <= len(correlation_id) <= 128:
        raise DecisionError("correlation_id must be between 1 and 128 characters")

    record = store.decide_review(review_id, statuses[decision], reviewer, reason, correlation_id)
    if record is None:
        raise ReviewConflict(f"review {review_id} not found or already decided")
    return record

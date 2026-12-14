"""Validate operator review decisions before handing them to persistence."""

from typing import Protocol

from commerceflow.review.woo_note import NOTE_JOB, note_dedupe_key
from commerceflow.store.base import NewJob, ReviewRecord, Store


class DecisionError(ValueError):
    """The review decision input is invalid."""


class ReviewConflict(Exception):
    """The review is missing or already decided."""


class DecisionStore(Protocol):
    def decide_review(
        self, review_id: int, status: str, reviewer: str, reason: str,
        correlation_id: str | None = None, follow_up: NewJob | None = None,
    ) -> ReviewRecord | None: ...


def note_job(review_id: int, *, hold_order: bool = False) -> NewJob:
    """Writes the decision onto the WooCommerce order. If the store stays unreachable through 10 attempts
    with backoff (several minutes), the job is dead; `cli review-notes --retry-failed` queues it again."""
    payload = {"review_id": review_id}
    if hold_order:
        payload["hold_order"] = True
    return NewJob(NOTE_JOB, payload, dedupe_key=note_dedupe_key(review_id), max_attempts=10)


def decide(
    store: DecisionStore, review_id: int, decision: str, reviewer: str, reason: str,
    correlation_id: str | None = None, *, write_to_woo: bool = False,
) -> ReviewRecord:
    """Records the decision. With write_to_woo, the note job is stored in the same transaction."""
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

    follow_up = note_job(review_id, hold_order=decision == "reject") if write_to_woo else None
    record = store.decide_review(review_id, statuses[decision], reviewer, reason, correlation_id, follow_up)
    if record is None:
        raise ReviewConflict(f"review {review_id} not found or already decided")
    return record


def queue_missing_notes(store: Store) -> list[int]:
    """Queues a note for every decided review that has none, e.g. decisions made before notes were turned on.
    Reviews whose note job already exists are skipped (dedupe key), so running it twice queues nothing new."""
    queued = []
    for status in ("approved", "rejected"):
        for review in store.list_reviews(status, limit=100_000):
            if review.woo_note_id is None and store.enqueue_job(note_job(review.id)) is not None:
                queued.append(review.id)
    return sorted(queued)

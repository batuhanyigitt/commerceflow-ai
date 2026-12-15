"""Store contract for retrying a failed AI suggestion."""

import pytest

from commerceflow.review.decisions import decide
from commerceflow.store.base import NewJob
from commerceflow.store.memory import InMemoryStore


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_failed_ai_retry_cannot_reopen_a_decided_review(decision):
    store = InMemoryStore()
    review_id, _ = store.open_review(1026, [{"code": "HIGH_VALUE"}])
    store.set_review_ai(review_id, "failed", ai_error="timeout")
    decide(store, review_id, decision, "anna", "Checked manually.")

    job = NewJob("ai_review", {"review_id": review_id})
    assert store.request_review_ai(review_id, job, retry_failed=True) is None
    assert store.list_jobs() == []
    review = store.get_review(review_id)
    assert review.ai_status == "failed"
    assert review.ai_error == "timeout"

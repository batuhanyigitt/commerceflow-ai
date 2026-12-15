"""Operator input must be valid before a decision or WooCommerce job is saved."""

import pytest

from commerceflow.review.decisions import DecisionError, decide
from commerceflow.store.memory import InMemoryStore


@pytest.mark.parametrize(
    ("reviewer", "reason", "correlation_id"),
    [
        ("   ", "Checked", "request"),
        ("a" * 121, "Checked", "request"),
        ("anna", "  four  ", "request"),
        ("anna", "x" * 1001, "request"),
        ("anna", "Checked", ""),
        ("anna", "Checked", "x" * 129),
    ],
)
def test_invalid_input_leaves_review_pending_without_side_effects(reviewer, reason, correlation_id):
    store = InMemoryStore()
    review_id, _ = store.open_review(1026, [])
    with pytest.raises(DecisionError):
        decide(store, review_id, "reject", reviewer, reason, correlation_id, write_to_woo=True)
    assert store.get_review(review_id).status == "pending"
    assert store.audit == []
    assert store.list_jobs() == []


@pytest.mark.parametrize(("name_length", "reason_length", "id_length"), [(1, 5, 1), (120, 1000, 128)])
def test_approval_accepts_trimmed_limits_without_requesting_a_hold(name_length, reason_length, id_length):
    store = InMemoryStore()
    review_id, _ = store.open_review(1026, [])
    name, reason = "ğ" * name_length, "ş" * reason_length
    review = decide(store, review_id, "approve", f" {name} ", f" {reason} ", "x" * id_length, write_to_woo=True)
    assert (review.status, review.decided_by, review.decision_reason) == ("approved", name, reason)
    [job] = store.list_jobs()
    assert job.payload == {"review_id": review_id}

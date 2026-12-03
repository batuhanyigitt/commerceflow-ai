"""The review queue (in-memory store): one open review per order, stale AI suggestions get reset."""

from commerceflow.domain.normalize import normalize_payload
from commerceflow.domain.rules import evaluate
from commerceflow.store.base import EventRecord
from commerceflow.store.memory import InMemoryStore


def stored(store, payload):
    """Put an order straight into the store (no webhook, no rules) and return it normalized."""
    order = normalize_payload(payload)
    event = EventRecord(f"test-{order.external_id}", "order.updated", order.external_id, None, payload)
    store.ingest_order_event(event, order)
    return order


def flags_of(order):
    return [f.to_dict() for f in evaluate(order).flags]


def test_rule_result_is_saved_on_the_order(order_payloads):
    store = InMemoryStore()
    result = evaluate(stored(store, order_payloads[1026]))
    store.save_rule_result(1026, result)
    flags = [f.to_dict() for f in result.flags]
    assert store.get_order(1026).extra == {"route": "fulfil", "flags": flags, "needs_review": True}


def test_one_pending_review_per_order(order_payloads):
    store = InMemoryStore()
    flags = flags_of(stored(store, order_payloads[1026]))
    assert store.open_review(1026, flags) == (1, True)   # created
    assert store.open_review(1026, flags) == (1, False)  # same review, refreshed
    assert len(store.list_reviews("pending")) == 1


def test_changed_flags_reset_a_stale_ai_suggestion(order_payloads):
    store = InMemoryStore()
    flags = flags_of(stored(store, order_payloads[1026]))
    review_id, _ = store.open_review(1026, flags)
    review = store.get_review(review_id)
    review.ai_status, review.ai_result, review.ai_error = "done", {"risk_level": "low"}, "old"  # pretend day 14 ran
    store.open_review(1026, flags)       # same facts -> AI result kept
    assert review.ai_status == "done"
    store.open_review(1026, flags[:1])   # facts changed -> AI result is stale
    assert (review.ai_status, review.ai_result, review.ai_error) == ("not_requested", None, None)


def test_a_decided_review_does_not_block_a_new_one(order_payloads):
    store = InMemoryStore()
    flags = flags_of(stored(store, order_payloads[1026]))
    first_id, _ = store.open_review(1026, flags)
    store.get_review(first_id).status = "approved"  # day 20 does this through a proper decision
    second_id, created = store.open_review(1026, flags)
    assert created and second_id != first_id
    assert [r.status for r in store.list_reviews()] == ["approved", "pending"]
    assert [r.id for r in store.list_reviews("pending")] == [second_id]


def test_list_order_ids_is_sorted(order_payloads):
    store = InMemoryStore()
    for external_id in (1003, 1001, 1002):
        stored(store, order_payloads[external_id])
    assert store.list_order_ids() == [1001, 1002, 1003]

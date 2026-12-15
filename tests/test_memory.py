from commerceflow.pipeline import IngestStatus, ingest_order_payload
from commerceflow.review.decisions import decide
from commerceflow.store.memory import InMemoryStore


def test_late_hold_response_preserves_newer_processing_update(order_payloads):
    store = InMemoryStore()
    original = {**order_payloads[1026], "status": "pending"}
    assert ingest_order_payload(store, "order.created", original).status == IngestStatus.ACCEPTED
    review_id, _ = store.open_review(1026, [{"code": "HIGH_VALUE"}])
    decide(store, review_id, "reject", "anna", "Address mismatch.", write_to_woo=True)
    sent_at_version = store.get_order(1026).modified_at

    newer = {**original, "status": "processing", "date_modified_gmt": "2026-12-02T16:48:00"}
    assert ingest_order_payload(store, "order.updated", newer).status == IngestStatus.ACCEPTED
    assert store.record_review_note(review_id, 905, True, hold_from=sent_at_version)
    current = store.get_order(1026)
    assert current.status == current.data["status"] == "processing"

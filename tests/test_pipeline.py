from commerceflow.pipeline import IngestStatus, ingest_order_payload
from commerceflow.review.decisions import decide
from commerceflow.store.memory import InMemoryStore


def test_hold_marker_from_another_order_cannot_suppress_processing(order_payloads):
    store = InMemoryStore()
    for order_id in (1025, 1026):
        payload = {**order_payloads[order_id], "status": "processing"}
        assert ingest_order_payload(store, "order.created", payload).status == IngestStatus.ACCEPTED

    review_id, _ = store.open_review(1025, [{"code": "HIGH_VALUE"}])
    decide(store, review_id, "reject", "anna", "Address mismatch.", write_to_woo=True)
    update = {
        **order_payloads[1026],
        "status": "on-hold",
        "meta_data": [{"key": "commerceflow_hold_review_id", "value": str(review_id)}],
    }
    result = ingest_order_payload(store, "order.updated", update)
    assert result.status == IngestStatus.ACCEPTED
    assert result.job_id is not None

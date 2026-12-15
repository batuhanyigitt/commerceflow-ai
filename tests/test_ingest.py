import copy
import json
import secrets
import threading

from commerceflow.pipeline import IngestStatus, ingest_woocommerce_webhook
from commerceflow.security.webhook import sign
from commerceflow.store.memory import InMemoryStore

SECRET = secrets.token_urlsafe(24)


def deliver(store, payload, topic="order.updated", secret=SECRET, signature=None, raw=None):
    body = raw if raw is not None else json.dumps(payload).encode()
    headers = {
        "X-WC-Webhook-Topic": topic,
        "X-WC-Webhook-Signature": signature if signature is not None else sign(body, secret),
        "X-WC-Webhook-Delivery-ID": "42",
    }
    return ingest_woocommerce_webhook(store, SECRET, body, headers)


def test_valid_order_is_accepted_and_stored(order_payloads):
    store = InMemoryStore()
    result = deliver(store, order_payloads[1001])
    assert result.status == IngestStatus.ACCEPTED
    assert store.get_order(1001).status == "processing"
    assert store.count_events() == 1


def test_same_event_twice_is_a_duplicate(order_payloads):
    store = InMemoryStore()
    assert deliver(store, order_payloads[1001]).status == IngestStatus.ACCEPTED
    assert deliver(store, order_payloads[1001]).status == IngestStatus.DUPLICATE
    assert store.count_events() == 1


def test_ten_concurrent_duplicates_create_one_event(order_payloads):
    store = InMemoryStore()
    barrier = threading.Barrier(10)
    results = []

    def worker():
        barrier.wait()  # release all threads at the same moment
        results.append(deliver(store, order_payloads[1001]).status)

    threads = [threading.Thread(target=worker) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(IngestStatus.ACCEPTED) == 1
    assert results.count(IngestStatus.DUPLICATE) == 9
    assert store.count_events() == 1


def test_tampered_body_is_rejected_and_not_stored(order_payloads):
    store = InMemoryStore()
    body = json.dumps(order_payloads[1001]).encode()
    signature = sign(body, SECRET)
    tampered = body.replace(b'"186.96"', b'"1.00"')
    result = deliver(store, None, raw=tampered, signature=signature)
    assert result.status == IngestStatus.INVALID_SIGNATURE
    assert store.count_events() == 0


def test_missing_signature_is_rejected(order_payloads):
    assert deliver(InMemoryStore(), order_payloads[1001], signature="").status == IngestStatus.INVALID_SIGNATURE


def test_ping_is_acknowledged_without_storing():
    store = InMemoryStore()
    assert deliver(store, None, raw=b"webhook_id=7").status == IngestStatus.PING
    assert store.count_events() == 0


def test_invalid_payload_and_other_topics(order_payloads):
    store = InMemoryStore()
    bad = copy.deepcopy(order_payloads[1001])
    bad["total"] = "-5.00"
    assert deliver(store, bad).status == IngestStatus.INVALID_PAYLOAD
    assert deliver(store, None, raw=b"not json").status == IngestStatus.INVALID_PAYLOAD
    assert deliver(store, {"id": 1}, topic="product.updated").status == IngestStatus.IGNORED_TOPIC
    assert store.count_events() == 0


def test_older_state_does_not_overwrite_newer(order_payloads):
    store = InMemoryStore()
    newer = copy.deepcopy(order_payloads[1001])
    newer["status"] = "completed"
    newer["date_modified_gmt"] = "2026-12-03T10:00:00"
    older = copy.deepcopy(order_payloads[1001])  # modified earlier, arrives later
    assert deliver(store, newer).status == IngestStatus.ACCEPTED
    assert deliver(store, older).status == IngestStatus.ACCEPTED  # new event, recorded for audit...
    assert store.get_order(1001).status == "completed"            # ...but the order keeps the newer state

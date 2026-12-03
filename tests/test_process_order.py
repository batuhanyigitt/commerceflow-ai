"""Rules wired into the pipeline: every accepted webhook is evaluated, flagged orders land in the queue."""

import json

import pytest

from commerceflow.pipeline import IngestStatus, ingest_woocommerce_webhook, process_order
from commerceflow.security.webhook import sign
from commerceflow.store.memory import InMemoryStore

SECRET = "s"


def ingest(store, payload):
    body = json.dumps(payload).encode()
    headers = {"X-WC-Webhook-Topic": "order.updated", "X-WC-Webhook-Signature": sign(body, SECRET)}
    return ingest_woocommerce_webhook(store, SECRET, body, headers)


def test_flagged_order_opens_exactly_one_review(order_payloads):
    store = InMemoryStore()
    ingest(store, order_payloads[1026])  # high value + country mismatch
    process_order(store, 1026)           # running the rules again (backfill) must not duplicate
    pending = store.list_reviews("pending")
    assert len(pending) == 1
    assert [f["code"] for f in pending[0].flags] == ["HIGH_VALUE", "COUNTRY_MISMATCH"]
    assert store.get_order(1026).extra["route"] == "fulfil"


def test_clean_order_opens_no_review(order_payloads):
    store = InMemoryStore()
    ingest(store, order_payloads[1001])
    assert store.list_reviews() == []
    assert store.get_order(1001).extra == {"route": "fulfil", "flags": [], "needs_review": False}


def test_all_fixtures_end_to_end(order_payloads):
    store = InMemoryStore()
    for payload in order_payloads.values():
        assert ingest(store, payload).status == IngestStatus.ACCEPTED
    assert len(store.list_reviews("pending")) == 28  # exactly what the hand-written labels predict


class RulesCrash(InMemoryStore):
    def save_rule_result(self, external_id, result):
        raise ConnectionError("database hiccup")


def test_a_rule_failure_does_not_lose_the_event(order_payloads):
    store = RulesCrash()
    assert ingest(store, order_payloads[1026]).status == IngestStatus.ACCEPTED
    assert store.count_events() == 1
    assert store.get_order(1026) is not None  # safe; `cli process-orders` can re-run the rules later


def test_process_order_needs_a_stored_order():
    with pytest.raises(LookupError):
        process_order(InMemoryStore(), 424242)

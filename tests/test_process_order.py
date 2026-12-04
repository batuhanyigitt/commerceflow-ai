"""Webhook -> job -> worker -> rules -> review queue, end to end on the in-memory store."""

import json

import pytest

from commerceflow.jobs.retry import PermanentError
from commerceflow.jobs.worker import Worker, run_until_idle
from commerceflow.pipeline import IngestStatus, build_handlers, ingest_woocommerce_webhook, process_order
from commerceflow.security.webhook import sign
from commerceflow.store.memory import InMemoryStore

SECRET = "s"


def ingest(store, payload):
    body = json.dumps(payload).encode()
    headers = {"X-WC-Webhook-Topic": "order.updated", "X-WC-Webhook-Signature": sign(body, SECRET)}
    return ingest_woocommerce_webhook(store, SECRET, body, headers)


def drain(store):
    return run_until_idle(Worker(store, build_handlers(store), worker_id="test"))


def test_the_webhook_only_enqueues_and_the_worker_does_the_work(order_payloads):
    store = InMemoryStore()
    first = ingest(store, order_payloads[1026])  # high value + country mismatch
    again = ingest(store, order_payloads[1026])
    assert first.status == IngestStatus.ACCEPTED and first.job_id is not None
    assert again.status == IngestStatus.DUPLICATE and again.job_id is None  # no second job
    assert store.list_reviews() == []                                      # nothing happened yet
    assert [o.outcome for o in drain(store)] == ["succeeded"]
    pending = store.list_reviews("pending")
    assert len(pending) == 1
    assert [f["code"] for f in pending[0].flags] == ["HIGH_VALUE", "COUNTRY_MISMATCH"]


def test_running_a_job_twice_does_not_duplicate_the_review(order_payloads):
    store = InMemoryStore()
    ingest(store, order_payloads[1026])
    drain(store)
    process_order(store, 1026)  # what happens when a crashed worker's job runs again
    assert len(store.list_reviews("pending")) == 1


def test_all_fixtures_end_to_end(order_payloads):
    store = InMemoryStore()
    for payload in order_payloads.values():
        assert ingest(store, payload).status == IngestStatus.ACCEPTED
    outcomes = drain(store)
    assert len(outcomes) == 40 and {o.outcome for o in outcomes} == {"succeeded"}
    assert len(store.list_reviews("pending")) == 28  # exactly what the hand-written labels predict


class FlakyRules(InMemoryStore):
    """The database hiccups the first time the rules try to save, then recovers."""

    def __init__(self):
        super().__init__()
        self.hiccups = 1

    def save_rule_result(self, external_id, result):
        if self.hiccups:
            self.hiccups -= 1
            raise ConnectionError("database hiccup")
        super().save_rule_result(external_id, result)


def test_a_rule_failure_is_retried_and_nothing_is_lost(order_payloads):
    store = FlakyRules()
    assert ingest(store, order_payloads[1026]).status == IngestStatus.ACCEPTED  # the webhook never sees it
    assert [o.outcome for o in drain(store)] == ["retry"]   # first attempt fails, job waits for its backoff
    job = store.list_jobs()[0]
    store.jobs[job.id].run_after = job.run_after.replace(year=2000)  # skip the wait
    assert [o.outcome for o in drain(store)] == ["succeeded"]
    assert len(store.list_reviews("pending")) == 1


def test_process_order_needs_a_stored_order():
    with pytest.raises(PermanentError):
        process_order(InMemoryStore(), 424242)

"""Same guarantees as the in-memory tests, but enforced by PostgreSQL.

These tests TRUNCATE tables, so they only run against a database whose name ends with "_test".
Set TEST_DATABASE_URL to enable them (see `make test-db`).
"""

import copy
import json
import os
import secrets
import threading

import pytest

pytest.importorskip("psycopg")
pytest.importorskip("psycopg_pool")
pytestmark = pytest.mark.db

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "")
if not TEST_DATABASE_URL:
    pytest.skip("TEST_DATABASE_URL not set", allow_module_level=True)

from psycopg.types.json import Jsonb  # noqa: E402

from commerceflow.db.migrate import apply  # noqa: E402
from commerceflow.domain.normalize import normalize_payload  # noqa: E402
from commerceflow.domain.rules import evaluate  # noqa: E402
from commerceflow.pipeline import IngestStatus, ingest_woocommerce_webhook  # noqa: E402
from commerceflow.security.webhook import sign  # noqa: E402
from commerceflow.store.base import EventRecord  # noqa: E402
from commerceflow.store.postgres import PostgresStore  # noqa: E402

SECRET = secrets.token_urlsafe(24)


@pytest.fixture
def store():
    s = PostgresStore(TEST_DATABASE_URL, min_size=10, max_size=12)
    s.pool.wait()  # block until 10 connections are open, so the threads really run in parallel
    with s.pool.connection() as conn:
        dbname = conn.info.dbname
    if not dbname.endswith("_test"):
        s.close()
        pytest.fail(f"refusing to TRUNCATE {dbname!r}: TEST_DATABASE_URL must point to a *_test database")
    apply(TEST_DATABASE_URL)
    with s.pool.connection() as conn:
        conn.execute("TRUNCATE events, orders, reviews, jobs, executions RESTART IDENTITY CASCADE")
    yield s
    s.close()


def deliver(store, payload):
    body = json.dumps(payload).encode()
    headers = {"X-WC-Webhook-Topic": "order.updated", "X-WC-Webhook-Signature": sign(body, SECRET)}
    return ingest_woocommerce_webhook(store, SECRET, body, headers)


def stored(store, payload):
    """Put an order straight into the store (no webhook, no rules) and return it normalized."""
    order = normalize_payload(payload)
    event = EventRecord(f"test-{order.external_id}", "order.updated", order.external_id, None, payload)
    store.ingest_order_event(event, order)
    return order


def test_order_round_trip(store, order_payloads):
    assert deliver(store, order_payloads[1001]).status == IngestStatus.ACCEPTED
    stored_order = store.get_order(1001)
    assert stored_order.status == "processing"
    assert stored_order.total == "186.96"               # NUMERIC -> exact text, no float rounding
    assert stored_order.modified_at.tzinfo is not None  # TIMESTAMPTZ comes back timezone-aware
    assert stored_order.data["external_id"] == 1001     # JSONB comes back as a dict
    assert store.get_order(999999) is None


def test_concurrent_duplicates_hit_the_unique_constraint(store, order_payloads):
    barrier = threading.Barrier(10)
    results = []

    def worker():
        barrier.wait()
        results.append(deliver(store, order_payloads[1001]).status)

    threads = [threading.Thread(target=worker) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(IngestStatus.ACCEPTED) == 1
    assert results.count(IngestStatus.DUPLICATE) == 9
    assert store.count_events() == 1


def test_older_state_does_not_overwrite_newer(store, order_payloads):
    newer = copy.deepcopy(order_payloads[1001])
    newer["status"] = "completed"
    newer["date_modified_gmt"] = "2026-12-03T10:00:00"
    older = copy.deepcopy(order_payloads[1001])
    assert deliver(store, newer).status == IngestStatus.ACCEPTED
    assert deliver(store, older).status == IngestStatus.ACCEPTED
    assert store.count_events() == 2                     # both events kept for audit
    assert store.get_order(1001).status == "completed"   # the WHERE clause blocked the older state


def test_rule_result_and_one_pending_review_per_order(store, order_payloads):
    result = evaluate(stored(store, order_payloads[1026]))
    store.save_rule_result(1026, result)
    flags = [f.to_dict() for f in result.flags]
    review_id, created = store.open_review(1026, flags)
    assert created
    assert store.open_review(1026, flags) == (review_id, False)  # ON CONFLICT ... WHERE status = 'pending'
    assert len(store.list_reviews("pending")) == 1
    assert store.get_order(1026).extra == {"route": "fulfil", "flags": flags, "needs_review": True}
    assert store.list_order_ids() == [1026]


def test_changed_flags_reset_a_stale_ai_suggestion(store, order_payloads):
    flags = [f.to_dict() for f in evaluate(stored(store, order_payloads[1026])).flags]
    review_id, _ = store.open_review(1026, flags)
    with store.pool.connection() as conn:  # pretend day 14 already ran
        conn.execute("UPDATE reviews SET ai_status = 'done', ai_result = %s, ai_error = 'old' WHERE id = %s",
                     (Jsonb({"risk_level": "low"}), review_id))
    store.open_review(1026, flags)       # same facts -> AI result kept
    assert store.get_review(review_id).ai_status == "done"
    store.open_review(1026, flags[:1])   # facts changed -> AI result is stale
    stale = store.get_review(review_id)
    assert (stale.ai_status, stale.ai_result, stale.ai_error) == ("not_requested", None, None)


def test_a_decided_review_does_not_block_a_new_one(store, order_payloads):
    flags = [f.to_dict() for f in evaluate(stored(store, order_payloads[1026])).flags]
    first_id, _ = store.open_review(1026, flags)
    with store.pool.connection() as conn:  # day 20 does this through a proper decision
        conn.execute("UPDATE reviews SET status = 'approved' WHERE id = %s", (first_id,))
    second_id, created = store.open_review(1026, flags)
    assert created and second_id != first_id
    assert [r.status for r in store.list_reviews()] == ["approved", "pending"]


def test_llm_calls_are_recorded(store):
    from decimal import Decimal

    from commerceflow.store.base import LLMCallRecord

    store.record_llm_call(LLMCallRecord(provider="fake", model="m", purpose="ping", outcome="ok", latency_ms=12,
                                        input_tokens=100, output_tokens=20, cost_estimate=Decimal("0.000140")))
    last = store.list_llm_calls(limit=1)[0]
    assert (last.provider, last.outcome, last.latency_ms, last.cost_estimate) == ("fake", "ok", 12, Decimal("0.00014"))
    assert last.id is not None and last.created_at is not None


def test_ten_workers_asking_for_ai_at_once_queue_one_job(store, order_payloads):
    from commerceflow.pipeline import process_order, request_ai_review

    deliver(store, order_payloads[1026])
    review_id = process_order(store, 1026).review_id
    jobs_before = len(store.list_jobs(limit=10_000))
    barrier = threading.Barrier(10)
    results = []

    def worker():
        barrier.wait()
        results.append(request_ai_review(store, review_id))

    threads = [threading.Thread(target=worker) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(True) == 1 and results.count(False) == 9
    assert len(store.list_jobs(limit=10_000)) == jobs_before + 1
    assert store.get_review(review_id).ai_status == "pending"


def test_ai_suggestion_round_trip(store, order_payloads):
    from commerceflow.pipeline import process_order

    deliver(store, order_payloads[1026])
    review_id = process_order(store, 1026).review_id
    store.set_review_ai(review_id, "done", ai_result={"suggested_action": "hold", "evidence": [{"field": "total"}]})
    review = store.get_review(review_id)
    assert review.ai_status == "done" and review.ai_result["evidence"][0]["field"] == "total"
    store.set_review_ai(review_id, "failed", ai_error="LLMRefusal: no")
    review = store.get_review(review_id)
    assert (review.ai_status, review.ai_result, review.ai_error) == ("failed", None, "LLMRefusal: no")

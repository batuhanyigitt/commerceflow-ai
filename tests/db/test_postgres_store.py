"""Same guarantees as the in-memory tests, but enforced by PostgreSQL.

These tests TRUNCATE tables, so they only run against a database whose name ends with "_test".
Set TEST_DATABASE_URL to enable them (see `make test-db`).
"""

import copy
import json
import os
import threading

import pytest

pytest.importorskip("psycopg")
pytest.importorskip("psycopg_pool")
pytestmark = pytest.mark.db

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "")
if not TEST_DATABASE_URL:
    pytest.skip("TEST_DATABASE_URL not set", allow_module_level=True)

from commerceflow.db.migrate import apply  # noqa: E402
from commerceflow.pipeline import IngestStatus, ingest_woocommerce_webhook  # noqa: E402
from commerceflow.security.webhook import sign  # noqa: E402
from commerceflow.store.postgres import PostgresStore  # noqa: E402

SECRET = "db-test-secret"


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
        conn.execute("TRUNCATE events, orders RESTART IDENTITY CASCADE")
    yield s
    s.close()


def deliver(store, payload):
    body = json.dumps(payload).encode()
    headers = {"X-WC-Webhook-Topic": "order.updated", "X-WC-Webhook-Signature": sign(body, SECRET)}
    return ingest_woocommerce_webhook(store, SECRET, body, headers)


def test_order_round_trip(store, order_payloads):
    assert deliver(store, order_payloads[1001]).status == IngestStatus.ACCEPTED
    stored = store.get_order(1001)
    assert stored.status == "processing"
    assert stored.total == "186.96"               # NUMERIC -> exact text, no float rounding
    assert stored.modified_at.tzinfo is not None  # TIMESTAMPTZ comes back timezone-aware
    assert stored.data["external_id"] == 1001     # JSONB comes back as a dict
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

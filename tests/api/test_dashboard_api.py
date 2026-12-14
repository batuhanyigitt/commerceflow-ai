"""The dashboard's read API: every route needs the key, list views carry no customer data, pages are bounded."""

import json
from decimal import Decimal

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from commerceflow.api.app import create_app  # noqa: E402
from commerceflow.config import Settings  # noqa: E402
from commerceflow.pipeline import ingest_woocommerce_webhook, process_order  # noqa: E402
from commerceflow.security.webhook import sign  # noqa: E402
from commerceflow.store.base import LLMCallRecord  # noqa: E402
from commerceflow.store.memory import InMemoryStore  # noqa: E402

SECRET, KEY = "w", "dashboard-test-key"
AUTH = {"Authorization": f"Bearer {KEY}"}
READ_ROUTES = ["/api/reviews", "/api/orders", "/api/tickets", "/api/executions", "/api/evals/latest"]


@pytest.fixture
def store(order_payloads):
    s = InMemoryStore()
    for order_id in (1001, 1002, 1026):
        body = json.dumps(order_payloads[order_id]).encode()
        ingest_woocommerce_webhook(s, SECRET, body, {"X-WC-Webhook-Topic": "order.updated",
                                                     "X-WC-Webhook-Signature": sign(body, SECRET)})
        process_order(s, order_id)
    s.add_ticket("Paczka?", "Gdzie jest moje zamówienie #1002? Mój telefon 600 700 800", 1002)
    s.add_ticket("Kargo", "Siparişim gelmedi", None)
    s.set_ticket_triage(1, "triaged", {"language": "pl", "category": "shipping_delay", "priority": "normal",
                                       "summary": "Asks where order 1002 is.", "suspicious_content": False,
                                       "draft_reply": "Dzień dobry, sprawdzimy. [agent name]", "warnings": []})
    s.record_llm_call(LLMCallRecord(provider="openai", model="m", purpose="risk_review", outcome="ok",
                                    latency_ms=812, input_tokens=900, output_tokens=120,
                                    cost_estimate=Decimal("0.000150")))
    return s


@pytest.fixture
def client(store, tmp_path):
    (tmp_path / "20261209T163737Z-orders-baseline.json").write_text(
        json.dumps({"summary": {"mode": "baseline", "rules_accuracy": 1.0, "wrong_cases": [1, 2]}}))
    (tmp_path / "20261209T164357Z-orders-live.json").write_text(
        json.dumps({"summary": {"mode": "live", "action_accuracy": 1.0}}))
    (tmp_path / "20261210T155326Z-triage-live-subset-partial.json").write_text(
        json.dumps({"tickets": 4, "stopped_reason": "LLMTransientError (HTTP 429)"}))
    (tmp_path / "20261211T000000Z-orders-live.json").write_text("{")      # half-written: skipped
    (tmp_path / "notes.json").write_text("{}")                             # not a report: skipped
    settings = Settings(woo_webhook_secret=SECRET, dashboard_api_key=KEY, eval_results_dir=str(tmp_path))
    with TestClient(create_app(settings, store=store)) as c:
        yield c


@pytest.mark.parametrize("route", READ_ROUTES)
@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}, {"Authorization": f"Basic {KEY}"},
                                     {"Authorization": "Bearer żółw".encode()}])  # non-ASCII must not crash
def test_every_dashboard_route_needs_the_key(client, route, headers):
    assert client.get(route, headers=headers).status_code == 401


@pytest.mark.parametrize("route", READ_ROUTES)
def test_dashboard_api_is_off_without_a_key(store, route):
    with TestClient(create_app(Settings(woo_webhook_secret=SECRET), store=store)) as c:
        assert c.get(route, headers=AUTH).status_code == 503


def test_orders_list_has_routing_facts_and_no_customer_data(client):
    body = client.get("/api/orders", headers=AUTH).json()
    assert [o["order_id"] for o in body["items"]] == [1026, 1002, 1001]
    flagged = body["items"][0]
    assert flagged["needs_review"] is True and flagged["flags"] and flagged["route"]
    text = json.dumps(body)
    assert "customer" not in text and "@" not in text


def test_orders_are_paged_with_a_cursor(client):
    first = client.get("/api/orders?limit=2", headers=AUTH).json()
    assert [o["order_id"] for o in first["items"]] == [1026, 1002] and first["next_before_id"] == 1002
    rest = client.get(f"/api/orders?limit=2&before_id={first['next_before_id']}", headers=AUTH).json()
    assert [o["order_id"] for o in rest["items"]] == [1001] and rest["next_before_id"] is None


def test_review_queue_pages_pending_reviews_without_gaps_or_duplicates(client, store):
    [original] = store.list_reviews("pending")
    decided_id, _ = store.open_review(1001, [])
    next_pending_id, _ = store.open_review(1002, [])
    store.decide_review(decided_id, "approved", "test-operator", "Reviewed manually")

    params = {"status": "pending", "limit": 1}
    first = client.get("/api/reviews", headers=AUTH, params=params)
    assert first.status_code == 200
    page = first.json()
    assert [row["review_id"] for row in page["items"]] == [original.id]
    assert page["next_after_id"] == original.id

    second = client.get("/api/reviews", headers=AUTH, params={**params, "after_id": page["next_after_id"]})
    assert second.status_code == 200
    page = second.json()
    assert [row["review_id"] for row in page["items"]] == [next_pending_id]
    assert page["next_after_id"] is None


@pytest.mark.parametrize("query", ["after_id=-1", "after_id=9223372036854775808", "status=unknown"])
def test_review_queue_rejects_invalid_filters_and_cursors(client, query):
    assert client.get(f"/api/reviews?{query}", headers=AUTH).status_code == 422


def test_tickets_show_the_triage_but_not_the_customers_text(client):
    items = client.get("/api/tickets", headers=AUTH).json()["items"]
    assert [t["ticket_id"] for t in items] == [2, 1]
    triaged = items[1]
    assert (triaged["category"], triaged["draft_reply"]) == ("shipping_delay", "Dzień dobry, sprawdzimy. [agent name]")
    assert "600 700 800" not in json.dumps(items)
    only_new = client.get("/api/tickets?status=new", headers=AUTH).json()["items"]
    assert [t["ticket_id"] for t in only_new] == [2]


def test_executions_list_jobs_attempts_and_llm_costs_as_text(client):
    body = client.get("/api/executions", headers=AUTH).json()
    assert {j["kind"] for j in body["jobs"]} >= {"triage_ticket"}
    assert body["llm_calls"][0]["cost_estimate"] == "0.000150"  # exact, never a float
    assert "payload" not in json.dumps(body["jobs"])


def test_latest_eval_per_suite_and_mode_skips_broken_files(client):
    items = client.get("/api/evals/latest", headers=AUTH).json()["items"]
    assert [(i["suite"], i["mode"]) for i in items] == [
        ("orders", "baseline"), ("orders", "live"), ("triage", "live-subset-partial")]
    live = items[1]
    assert live["file"] == "20261209T164357Z-orders-live.json" and live["metrics"]["action_accuracy"] == 1.0
    assert "wrong_cases" not in items[0]["metrics"]  # lists and objects stay in the report file
    assert items[2]["metrics"]["stopped_reason"] == "LLMTransientError (HTTP 429)"


@pytest.mark.parametrize("query", ["limit=0", "limit=101", "before_id=0", "before_id=-5", "status=sent"])
def test_bad_page_parameters_are_rejected(client, query):
    assert client.get(f"/api/tickets?{query}", headers=AUTH).status_code == 422

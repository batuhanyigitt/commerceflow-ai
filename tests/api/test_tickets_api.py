"""POST /tickets: every ticket costs an LLM call, so only a caller with the key may post one."""

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from commerceflow.api.app import create_app  # noqa: E402
from commerceflow.config import Settings  # noqa: E402
from commerceflow.store.memory import InMemoryStore  # noqa: E402

KEY = "tickets-test-key"
TICKET = {"subject": "Gdzie jest paczka?", "body": "Zamówienie #1004 nadal w realizacji.", "order_id": 1004}


def client_for(store, key=KEY, provider="baseline"):
    settings = Settings(woo_webhook_secret="w", tickets_api_key=key, llm_provider=provider)
    return TestClient(create_app(settings, store=store))


def test_a_ticket_is_stored_and_its_triage_queued():
    store = InMemoryStore()
    with client_for(store) as client:
        response = client.post("/tickets", json=TICKET, headers={"Authorization": f"Bearer {KEY}"})
    assert response.status_code == 202
    assert store.get_ticket(response.json()["ticket_id"]).status == "new"
    assert [job.kind for job in store.jobs.values()] == ["triage_ticket"]


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}, {"Authorization": KEY},
                                     {"Authorization": "Bearer żółw".encode()}])
def test_a_ticket_without_the_key_is_refused_and_nothing_is_stored(headers):
    store = InMemoryStore()
    with client_for(store) as client:
        assert client.post("/tickets", json=TICKET, headers=headers).status_code == 401
    assert store.jobs == {}


@pytest.mark.parametrize("key, provider", [("", "baseline"), (KEY, "fake")])
def test_intake_is_off_without_a_key_or_a_provider(key, provider):
    with client_for(InMemoryStore(), key=key, provider=provider) as client:
        response = client.post("/tickets", json=TICKET, headers={"Authorization": f"Bearer {KEY}"})
    assert response.status_code == 503


@pytest.mark.parametrize("bad", [
    {"subject": " ", "body": "x"},
    {"subject": "x", "body": "y" * 5001},
    {"subject": "x", "body": "y", "extra": 1},
    {"subject": "x", "body": "y", "order_id": "7"},  # strict: a string is not an order id
])
def test_invalid_tickets_are_rejected(bad):
    with client_for(InMemoryStore()) as client:
        assert client.post("/tickets", json=bad, headers={"Authorization": f"Bearer {KEY}"}).status_code == 422

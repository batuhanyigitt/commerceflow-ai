import json
import secrets

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from commerceflow.api.app import STATUS_CODES, create_app  # noqa: E402
from commerceflow.config import Settings  # noqa: E402
from commerceflow.pipeline import IngestStatus  # noqa: E402
from commerceflow.security.webhook import sign  # noqa: E402
from commerceflow.store.memory import InMemoryStore  # noqa: E402

SECRET = secrets.token_urlsafe(24)


@pytest.fixture
def store():
    return InMemoryStore()


@pytest.fixture
def client(store):
    app = create_app(Settings(woo_webhook_secret=SECRET), store=store)
    with TestClient(app) as c:  # "with" runs the lifespan (startup + shutdown)
        yield c


def post(client, body: bytes, signature: str | None, topic="order.updated"):
    headers = {"X-WC-Webhook-Topic": topic, "Content-Type": "application/json"}
    if signature is not None:
        headers["X-WC-Webhook-Signature"] = signature
    return client.post("/webhooks/woocommerce", content=body, headers=headers)


def test_every_status_has_an_http_code():
    assert set(STATUS_CODES) == set(IngestStatus)


def test_accepted_then_duplicate(client, store, order_payloads):
    body = json.dumps(order_payloads[1001]).encode()
    first = post(client, body, sign(body, SECRET))
    assert first.status_code == 202
    assert first.json()["status"] == "accepted"
    second = post(client, body, sign(body, SECRET))
    assert second.status_code == 200
    assert second.json() == {"status": "duplicate", "event_id": first.json()["event_id"]}
    assert store.count_events() == 1


def test_rejections_store_nothing(client, store, order_payloads):
    body = json.dumps(order_payloads[1001]).encode()
    assert post(client, body, "wrong").status_code == 401
    assert post(client, body, None).status_code == 401
    bad = b"{not json"
    assert post(client, bad, sign(bad, SECRET)).status_code == 400
    negative = json.dumps({**order_payloads[1001], "total": "-5.00"}).encode()
    assert post(client, negative, sign(negative, SECRET)).status_code == 400
    assert store.count_events() == 0


def test_ping_and_other_topics_are_2xx(client):
    assert post(client, b"webhook_id=3", None).status_code == 200
    other = b'{"id": 7}'
    assert post(client, other, sign(other, SECRET), topic="product.updated").status_code == 202


def test_ready_endpoint(client):
    assert client.get("/health/ready").json() == {"status": "ready"}


class BrokenStore(InMemoryStore):
    def ping(self) -> bool:
        raise ConnectionError("database is down")


def test_ready_reports_503_when_the_store_is_down():
    app = create_app(Settings(woo_webhook_secret=SECRET), store=BrokenStore())
    with TestClient(app) as c:
        response = c.get("/health/ready")
    assert response.status_code == 503
    assert response.json() == {"status": "unavailable", "error": "ConnectionError"}


@pytest.mark.parametrize(
    ("settings", "missing"),
    [
        (Settings(), "WOO_WEBHOOK_SECRET"),
        (Settings(woo_webhook_secret="x"), "DATABASE_URL"),
    ],
)
def test_startup_fails_fast_without_required_settings(settings, missing):
    with pytest.raises(RuntimeError, match=missing), TestClient(create_app(settings)):
        pass

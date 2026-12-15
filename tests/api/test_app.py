"""Access control on the dashboard's write endpoint."""

import secrets

import pytest
from fastapi.testclient import TestClient

from commerceflow.api.app import create_app
from commerceflow.config import Settings
from commerceflow.store.memory import InMemoryStore


@pytest.mark.parametrize("credential", ["missing", "wrong", "valid"])
def test_only_authenticated_operator_can_reject_review(credential):
    store = InMemoryStore()
    review_id, _ = store.open_review(1026, [{"code": "HIGH_VALUE"}])
    settings = Settings(woo_webhook_secret=secrets.token_urlsafe(), dashboard_api_key=secrets.token_urlsafe())
    headers = {"X-Reviewer": "anna"}
    if credential != "missing":
        key = settings.dashboard_api_key if credential == "valid" else secrets.token_urlsafe()
        headers["Authorization"] = f"Bearer {key}"

    with TestClient(create_app(settings, store=store)) as client:
        response = client.post(
            f"/api/reviews/{review_id}/decision",
            headers=headers,
            json={"decision": "reject", "reason": "Address mismatch."},
        )

    if credential == "valid":
        assert response.status_code == 200
        assert store.get_review(review_id).status == "rejected"
    else:
        assert response.status_code == 401
        assert response.headers["www-authenticate"] == "Bearer"
        assert store.get_review(review_id).status == "pending"

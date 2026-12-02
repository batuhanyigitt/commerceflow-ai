import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from commerceflow.api.app import create_app  # noqa: E402
from commerceflow.config import Settings  # noqa: E402


def test_health_returns_ok():
    client = TestClient(create_app(Settings()))
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"

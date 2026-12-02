import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="session")
def order_payloads() -> dict[int, dict]:
    """All synthetic WooCommerce order payloads keyed by order id."""
    out = {}
    for path in sorted((ROOT / "fixtures" / "orders").glob("order_*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        out[data["id"]] = data
    return out


@pytest.fixture(scope="session")
def labeled_orders() -> list[dict]:
    path = ROOT / "evals" / "datasets" / "orders_v1.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

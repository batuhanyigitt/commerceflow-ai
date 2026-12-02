"""Seed a WooCommerce SANDBOX with the fixture catalog and orders.

    python scripts/seed_woocommerce.py --limit 20

Needs WRITE credentials, so use a separate admin key / application password only for seeding:
    WOO_BASE_URL, WOO_SEED_USER, WOO_SEED_PASSWORD   (from .env)

The application itself uses the READ-ONLY credentials (WOO_AUTH_USER / WOO_AUTH_PASSWORD).
WooCommerce recalculates totals from product prices, so seeded orders are realistic sandbox data,
not exact copies of the fixtures. Evals use the fixtures directly.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from commerceflow.config import load_dotenv  # noqa: E402


def main() -> int:
    import httpx

    load_dotenv(ROOT / ".env")
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=20)
    args = parser.parse_args()

    def ok(resp: httpx.Response):
        resp.raise_for_status()
        return resp.json()

    base = os.environ["WOO_BASE_URL"].rstrip("/") + "/wp-json/wc/v3"
    auth = (os.environ["WOO_SEED_USER"], os.environ["WOO_SEED_PASSWORD"])
    client = httpx.Client(auth=auth, timeout=20)

    fixtures = [json.loads(p.read_text(encoding="utf-8"))
                for p in sorted((ROOT / "fixtures" / "orders").glob("order_*.json"))]

    # 1) products: create once per SKU (idempotent: look up by SKU first)
    product_ids: dict[str, int] = {}
    for order in fixtures:
        for li in order["line_items"]:
            sku = li["sku"]
            if sku in product_ids:
                continue
            found = ok(client.get(f"{base}/products", params={"sku": sku}))
            if found:
                product_ids[sku] = found[0]["id"]
                continue
            created = ok(client.post(f"{base}/products", json={
                "name": li["name"], "sku": sku, "type": "simple",
                "regular_price": str(li["price"]), "manage_stock": True, "stock_quantity": 500,
            }))
            product_ids[sku] = created["id"]
            print(f"product {sku} -> {created['id']}")

    # 2) orders
    for order in fixtures[: args.limit]:
        body = {
            "status": order["status"] if order["status"] in {
                "pending", "processing", "on-hold", "completed", "cancelled", "refunded", "failed"} else "on-hold",
            "currency": order["currency"],
            "payment_method": order["payment_method"],
            "payment_method_title": order["payment_method_title"],
            "set_paid": order["status"] in {"processing", "completed"},
            "customer_note": order["customer_note"],
            "billing": order["billing"],
            "shipping": order["shipping"],
            "line_items": [{"product_id": product_ids[li["sku"]], "quantity": li["quantity"]}
                           for li in order["line_items"]],
            "shipping_lines": [{"method_id": "flat_rate", "method_title": "Flat rate",
                                "total": order["shipping_total"]}],
        }
        created = ok(client.post(f"{base}/orders", json=body))
        print(f"order fixture {order['id']} -> sandbox order {created['id']} ({created['status']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

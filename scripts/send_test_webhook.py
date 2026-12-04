"""Send signed (or deliberately broken) WooCommerce-style webhooks to the local API.

Examples:
    python scripts/send_test_webhook.py --order 1001                   # valid -> 202 accepted
    python scripts/send_test_webhook.py --order 1001                   # same again -> 200 duplicate
    python scripts/send_test_webhook.py --order 1001 --tamper          # body changed after signing -> 401
    python scripts/send_test_webhook.py --order 1001 --no-signature    # -> 401
    python scripts/send_test_webhook.py --order 1002 --concurrency 10  # 10 copies at once -> one 202, nine 200
    python scripts/send_test_webhook.py --all                          # every fixture once
    python scripts/send_test_webhook.py --order 1027 --touch           # "just modified" -> a new event

Standard library only: it plays the role of WooCommerce, so it must not reuse our own code.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import sys
import threading
import urllib.error
import urllib.request
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures" / "orders"


def load_secret() -> str:
    secret = os.environ.get("WOO_WEBHOOK_SECRET", "")
    env_file = ROOT / ".env"
    if not secret and env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.startswith("WOO_WEBHOOK_SECRET="):
                secret = line.split("=", 1)[1].strip().strip("'\"")
    if not secret:
        sys.exit("WOO_WEBHOOK_SECRET is not set (env or .env)")
    return secret


def send(url: str, body: bytes, signature: str | None, topic: str) -> tuple[int, str]:
    headers = {
        "Content-Type": "application/json",
        "X-WC-Webhook-Topic": topic,
        "X-WC-Webhook-Delivery-ID": "manual-test",
    }
    if signature is not None:
        headers["X-WC-Webhook-Signature"] = signature
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as exc:  # 4xx/5xx still carry a useful body
        return exc.code, exc.read().decode()


def fire(url: str, body: bytes, signature: str | None, topic: str, copies: int) -> list[tuple[int, str]]:
    """Send `copies` identical requests, released at the same moment."""
    barrier = threading.Barrier(copies)
    results: list[tuple[int, str]] = []

    def worker() -> None:
        barrier.wait()
        results.append(send(url, body, signature, topic))  # list.append is thread-safe

    threads = [threading.Thread(target=worker) for _ in range(copies)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", default="http://localhost:8000/webhooks/woocommerce")
    parser.add_argument("--order", type=int, default=1001, help="fixture order id (fixtures/orders/order_<id>.json)")
    parser.add_argument("--all", action="store_true", help="send every fixture once")
    parser.add_argument("--topic", default="order.updated")
    parser.add_argument("--tamper", action="store_true", help="change the body after signing")
    parser.add_argument("--no-signature", action="store_true", help="omit the signature header")
    parser.add_argument("--concurrency", type=int, default=1, help="identical copies sent at the same moment")
    parser.add_argument("--touch", action="store_true", help="set date_modified to now: a new order state")
    args = parser.parse_args()
    secret = load_secret()

    paths = sorted(FIXTURES.glob("order_*.json")) if args.all else [FIXTURES / f"order_{args.order}.json"]
    totals: Counter[int] = Counter()

    for path in paths:
        if not path.exists():
            sys.exit(f"no such fixture: {path.relative_to(ROOT)}")
        payload = json.loads(path.read_text(encoding="utf-8"))
        if args.touch:  # as if someone just edited the order in wp-admin
            payload["date_modified_gmt"] = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S")
        body = json.dumps(payload).encode()
        signature = base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()
        if args.tamper:
            body = body.replace(b'"status"', b'"status" ', 1)  # one extra space: same data, different bytes
        if args.no_signature:
            signature = None

        for status, text in fire(args.url, body, signature, args.topic, args.concurrency):
            print(f"{path.name}: {status} {text}")
            totals[status] += 1

    print("summary:", ", ".join(f"{code} x{n}" for code, n in sorted(totals.items())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

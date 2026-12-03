"""Command line entry points: python -m commerceflow.cli <command>"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from typing import TYPE_CHECKING

from commerceflow.config import Settings, load_dotenv

if TYPE_CHECKING:
    from commerceflow.integrations.woo_client import WooClient


def cmd_migrate(settings: Settings, _args: argparse.Namespace) -> int:
    from commerceflow.db.migrate import apply

    settings.require("database_url")
    applied = apply(settings.database_url)
    print(f"applied: {applied}" if applied else "database is up to date")
    return 0


def woo_client(settings: Settings) -> WooClient:
    from commerceflow.http import HttpxTransport
    from commerceflow.integrations.woo_client import WooClient

    settings.require("woo_base_url", "woo_auth_user", "woo_auth_password")
    return WooClient(settings.woo_base_url, settings.woo_auth_user, settings.woo_auth_password,
                     HttpxTransport(), timeout=settings.woo_timeout_s)


def cmd_woo_orders(settings: Settings, args: argparse.Namespace) -> int:
    """Smoke test for the read-only connection: print the first N orders."""
    from commerceflow.domain.normalize import normalize_payload

    for i, payload in enumerate(woo_client(settings).iter_orders()):
        if i >= args.limit:
            break
        o = normalize_payload(payload)
        route = f"{o.billing_country}->{o.shipping_country}"
        print(f"#{o.external_id:<6} {o.status:<12} {o.total:>10} {o.currency}  {route}")
    return 0


def cmd_process_orders(settings: Settings, _args: argparse.Namespace) -> int:
    """Run the rules again on every stored order (backfill after adding or changing a rule)."""
    from commerceflow.pipeline import process_order
    from commerceflow.store.postgres import PostgresStore

    settings.require("database_url")
    store = PostgresStore(settings.database_url, max_size=2)
    try:
        routes: Counter[str] = Counter()
        flagged = 0
        ids = store.list_order_ids()
        for external_id in ids:
            result = process_order(store, external_id)
            routes[result.rules.route.value] += 1
            if result.review_id is not None:
                flagged += 1
        print(f"processed {len(ids)} orders: " + ", ".join(f"{r}={n}" for r, n in sorted(routes.items())))
        print(f"need review: {flagged}, open reviews: {len(store.list_reviews('pending', limit=10_000))}")
    finally:
        store.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    settings = Settings.from_env()
    parser = argparse.ArgumentParser(prog="commerceflow")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("migrate", help="apply pending SQL migrations").set_defaults(func=cmd_migrate)
    p = sub.add_parser("woo-orders", help="list orders from the WooCommerce sandbox (read-only)")
    p.add_argument("--limit", type=int, default=10)
    p.set_defaults(func=cmd_woo_orders)
    sub.add_parser("process-orders", help="re-run the rules on every stored order").set_defaults(
        func=cmd_process_orders)
    args = parser.parse_args(argv)
    return int(args.func(settings, args))


if __name__ == "__main__":
    sys.exit(main())

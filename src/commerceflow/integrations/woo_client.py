"""Read-only WooCommerce REST client (wc/v3).

Authentication is HTTP Basic:
* HTTPS store (LocalWP with trusted SSL, production): consumer_key / consumer_secret of a READ-ONLY REST key.
* Plain-HTTP Docker sandbox: WordPress username + application password (WP_ENVIRONMENT_TYPE=local).

We only need reads: webhooks deliver changes, this client backfills/reconciles what webhooks missed.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime
from typing import Any

from commerceflow.http import HttpResponse, HttpTransport


class WooApiError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"WooCommerce API {status}: {message}")
        self.status = status


class WooClient:
    def __init__(
        self,
        base_url: str,
        user: str,
        password: str,
        transport: HttpTransport,
        *,
        timeout: float = 10.0,
        per_page: int = 50,
    ) -> None:
        self.base = base_url.rstrip("/") + "/wp-json/wc/v3"
        self.auth = (user, password)
        self.transport = transport
        self.timeout = timeout
        self.per_page = per_page

    def _get(self, path: str, params: dict[str, Any] | None = None) -> HttpResponse:
        resp = self.transport.request("GET", self.base + path, params=params, auth=self.auth, timeout=self.timeout)
        if resp.status >= 400:
            raise WooApiError(resp.status, resp.text(200))
        return resp

    def get_order(self, order_id: int) -> dict[str, Any]:
        data = self._get(f"/orders/{order_id}").json()
        if not isinstance(data, dict):
            raise WooApiError(200, "unexpected response shape")
        return data

    def iter_orders(self, *, modified_after: datetime | None = None, status: str = "any") -> Iterator[dict[str, Any]]:
        """Yield every order once, following pagination (X-WP-TotalPages)."""
        seen: set[int] = set()
        page = 1
        while True:
            params: dict[str, Any] = {
                "page": page, "per_page": self.per_page, "status": status, "orderby": "id", "order": "asc",
            }
            if modified_after is not None:
                params["modified_after"] = modified_after.strftime("%Y-%m-%dT%H:%M:%S")
                params["dates_are_gmt"] = "true"
            resp = self._get("/orders", params)
            items = resp.json() or []
            for item in items:
                # Data can change while we paginate; an order may show up on two pages. Yield it once.
                if item["id"] not in seen:
                    seen.add(item["id"])
                    yield item
            total_pages = int(resp.headers.get("x-wp-totalpages", "1") or "1")
            if not items or page >= total_pages:
                return
            page += 1

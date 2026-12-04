"""Read-only WooCommerce REST client (wc/v3).

Authentication is HTTP Basic:
* HTTPS store (LocalWP with trusted SSL, production): consumer_key / consumer_secret of a READ-ONLY REST key.
* Plain-HTTP Docker sandbox: WordPress username + application password (WP_ENVIRONMENT_TYPE=local).

We only need reads: webhooks deliver changes, this client backfills/reconciles what webhooks missed.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator
from datetime import datetime
from typing import Any

from commerceflow.http import HttpResponse, HttpTransport, TransportError
from commerceflow.jobs.retry import (
    PermanentError,
    RetryPolicy,
    TransientError,
    call_with_retries,
    is_transient_status,
    parse_retry_after,
)

log = logging.getLogger("commerceflow.woo")


class WooApiError(PermanentError):
    """4xx from WooCommerce: wrong credentials, missing permission, unknown order. Retrying won't help."""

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
        retry_policy: RetryPolicy | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.base = base_url.rstrip("/") + "/wp-json/wc/v3"
        self.auth = (user, password)
        self.transport = transport
        self.timeout = timeout
        self.per_page = per_page
        self.retry_policy = retry_policy or RetryPolicy(max_attempts=4, base_delay=1.0, max_delay=20.0)
        self.sleep = sleep

    def _get(self, path: str, params: dict[str, Any] | None = None) -> HttpResponse:
        url = self.base + path

        def once() -> HttpResponse:
            try:
                resp = self.transport.request("GET", url, params=params, auth=self.auth, timeout=self.timeout)
            except TransportError as exc:  # includes timeouts
                raise TransientError(f"network error: {exc}") from exc
            if is_transient_status(resp.status):
                wait = parse_retry_after(resp.headers.get("retry-after"))
                raise TransientError(f"HTTP {resp.status}", retry_after=wait)
            if resp.status >= 400:
                raise WooApiError(resp.status, resp.text(200))
            return resp

        def on_retry(attempt: int, exc: Exception, wait: float) -> None:
            log.warning("GET %s failed (attempt %s): %s; retrying in %.1fs", path, attempt, exc, wait)

        return call_with_retries(once, self.retry_policy, sleep=self.sleep, on_retry=on_retry)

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

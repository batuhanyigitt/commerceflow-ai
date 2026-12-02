"""A tiny HTTP abstraction used by every outbound integration (WooCommerce, LLM providers).

Why wrap httpx at all?
* Tests can inject a fake transport and simulate 429/500/timeouts without a network.
* All integrations get the same timeout and error types, so retry logic can be shared.
"""

from __future__ import annotations

import json as jsonlib
from dataclasses import dataclass, field
from typing import Any, Protocol


class TransportError(Exception):
    """Network-level failure: DNS, connection refused, TLS, reset."""


class TransportTimeout(TransportError):
    """The request did not finish within the timeout."""


@dataclass
class HttpResponse:
    status: int
    headers: dict[str, str] = field(default_factory=dict)  # keys are lower-case
    body: bytes = b""

    def json(self) -> Any:
        return jsonlib.loads(self.body.decode("utf-8")) if self.body else None

    def text(self, limit: int = 500) -> str:
        return self.body[:limit].decode("utf-8", errors="replace")


class HttpTransport(Protocol):
    def request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        json: Any = None,
        auth: tuple[str, str] | None = None,
        timeout: float = 10.0,
    ) -> HttpResponse: ...


class HttpxTransport:
    """Production transport. httpx is imported lazily so unit tests don't need it."""

    def __init__(self) -> None:
        import httpx

        self._httpx = httpx
        self._client = httpx.Client(follow_redirects=False)

    def request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        json: Any = None,
        auth: tuple[str, str] | None = None,
        timeout: float = 10.0,
    ) -> HttpResponse:
        try:
            r = self._client.request(method, url, params=params, headers=headers, json=json, auth=auth,
                                     timeout=timeout)
        except self._httpx.TimeoutException as exc:
            raise TransportTimeout(str(exc)) from exc
        except self._httpx.TransportError as exc:
            raise TransportError(str(exc)) from exc
        return HttpResponse(status=r.status_code, headers={k.lower(): v for k, v in r.headers.items()},
                            body=r.content)

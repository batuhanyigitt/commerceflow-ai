"""Test doubles shared by unit tests, evals and failure simulations."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from commerceflow.http import HttpResponse


def json_response(data: Any, status: int = 200, headers: dict[str, str] | None = None) -> HttpResponse:
    return HttpResponse(status=status, headers={k.lower(): v for k, v in (headers or {}).items()},
                        body=json.dumps(data).encode())


@dataclass
class RecordedRequest:
    method: str
    url: str
    params: dict[str, Any] | None
    headers: dict[str, str] | None
    json: Any
    auth: tuple[str, str] | None
    timeout: float


@dataclass
class ScriptedTransport:
    """Returns scripted responses in order. An Exception in the script is raised instead.

    Either pass `script` (a list consumed front to back) or `handler` (called for every request).
    """

    script: list[HttpResponse | Exception] = field(default_factory=list)
    handler: Callable[[RecordedRequest], HttpResponse] | None = None
    requests: list[RecordedRequest] = field(default_factory=list)

    def request(self, method: str, url: str, *, params: dict[str, Any] | None = None,
                headers: dict[str, str] | None = None, json: Any = None,
                auth: tuple[str, str] | None = None, timeout: float = 10.0) -> HttpResponse:
        req = RecordedRequest(method, url, params, headers, json, auth, timeout)
        self.requests.append(req)
        if self.handler is not None:
            return self.handler(req)
        if not self.script:
            raise AssertionError(f"unexpected request: {method} {url}")
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

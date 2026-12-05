"""A scripted provider for tests and offline evals. No network, no cost, fully deterministic."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from commerceflow.llm.base import LLMResult

Responder = Callable[[str, str, str], "dict[str, Any] | Exception"]


@dataclass
class FakeCall:
    system: str
    user: str
    schema_name: str


@dataclass
class FakeProvider:
    responder: Responder | None = None
    model: str = "fake-1"
    name: str = "fake"
    calls: list[FakeCall] = field(default_factory=list)

    def complete_json(self, *, system: str, user: str, schema: dict[str, Any], schema_name: str) -> LLMResult:
        self.calls.append(FakeCall(system, user, schema_name))
        out = self.responder(system, user, schema_name) if self.responder else {}
        if isinstance(out, Exception):
            raise out
        return LLMResult(data=out, provider=self.name, model=self.model, latency_ms=0,
                         input_tokens=(len(system) + len(user)) // 4, output_tokens=len(str(out)) // 4)

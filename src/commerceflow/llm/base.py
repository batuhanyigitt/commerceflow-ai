"""Provider-neutral LLM types.

Business code depends on `LLMProvider`, never on a vendor SDK. Swapping OpenAI for Anthropic or a local
Ollama model is a configuration change, and tests run against `FakeProvider` without credentials.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any, Protocol

from pydantic import BaseModel

from commerceflow.jobs.retry import PermanentError, TransientError


class LLMError(PermanentError):
    """The call failed in a way that retrying will not fix (bad key, bad request, ...)."""


class LLMTransientError(TransientError):
    """Rate limit, overload, timeout: try again later."""


class LLMRefusal(LLMError):
    """The model declined to answer."""


class LLMInvalidOutput(LLMError):
    """The model answered, but not in the shape we asked for."""


@dataclass
class LLMResult:
    data: dict[str, Any]
    provider: str
    model: str
    latency_ms: int
    input_tokens: int | None = None
    output_tokens: int | None = None


class LLMProvider(Protocol):
    # Read-only properties, so a wrapper like MeteredProvider (which only exposes them) also counts as a
    # provider. A plain attribute here would mean "anyone may assign to it".
    @property
    def name(self) -> str: ...

    @property
    def model(self) -> str: ...

    def complete_json(self, *, system: str, user: str, schema: dict[str, Any], schema_name: str) -> LLMResult:
        """Return an object that follows `schema`. Raise LLMRefusal / LLMInvalidOutput / LLMTransientError."""
        ...


# --- JSON schema helpers ------------------------------------------------------------------------

# Keywords we validate ourselves with pydantic after the call. Some providers' strict modes reject them,
# so we strip them from the schema we SEND, but never from the schema we ENFORCE.
_STRIP = {"title", "default", "minLength", "maxLength", "minItems", "maxItems", "pattern", "format",
          "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "examples"}


def _inline(node: Any, defs: dict[str, Any]) -> Any:
    if isinstance(node, dict):
        if "$ref" in node:
            name = node["$ref"].split("/")[-1]
            return _inline(copy.deepcopy(defs[name]), defs)
        return {k: _inline(v, defs) for k, v in node.items() if k != "$defs"}
    if isinstance(node, list):
        return [_inline(v, defs) for v in node]
    return node


def _strictify(node: Any) -> Any:
    if isinstance(node, list):
        return [_strictify(v) for v in node]
    if not isinstance(node, dict):
        return node
    out: dict[str, Any] = {}
    for key, value in node.items():
        if key == "properties" and isinstance(value, dict):
            # keys here are FIELD NAMES (a field may be called "title" or "format"), not schema keywords
            out[key] = {name: _strictify(sub) for name, sub in value.items()}
        elif key not in _STRIP:
            out[key] = _strictify(value)
    if out.get("type") == "object" and "properties" in out:
        out["additionalProperties"] = False
        out["required"] = list(out["properties"])
    return out


def provider_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Pydantic model -> self-contained, strict JSON schema suitable for structured-output APIs."""
    raw = model.model_json_schema()
    schema: dict[str, Any] = _strictify(_inline(raw, raw.get("$defs", {})))
    return schema

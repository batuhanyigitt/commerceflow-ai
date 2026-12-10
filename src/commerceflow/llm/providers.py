"""OpenAI, Anthropic and Ollama adapters over plain HTTP (no vendor SDKs).

Each adapter does three things only: build the request, map transport/HTTP errors to our error types,
and parse the answer into an LLMResult. Prompting and validation live elsewhere.

API shapes used (checked against the providers' docs in December 2026; re-check if a call starts failing):
* OpenAI      POST /v1/chat/completions   response_format = {"type": "json_schema", ..., "strict": true}
* Anthropic   POST /v1/messages           output_config = {"format": {"type": "json_schema", "schema": ...}}
* Ollama      POST /api/chat              "format": <json schema>
"""

from __future__ import annotations

import json
import time
from typing import Any

from commerceflow.http import HttpResponse, HttpTransport, TransportError
from commerceflow.jobs.retry import is_transient_status, parse_retry_after
from commerceflow.llm.base import (
    LLMError,
    LLMInvalidOutput,
    LLMRefusal,
    LLMResult,
    LLMTransientError,
)
from commerceflow.tools.assistant import ModelTurn, ToolCall, ToolExchange
from commerceflow.tools.registry import ToolDefinition

# OpenAI also answers 429 when the account is out of credit or over a spend limit. Waiting does not fix
# those, so they are permanent errors, not rate limits. (A real rate limit has type "rate_limit_error".)
_BILLING_ERRORS = frozenset({"insufficient_quota", "credit_balance_exhausted", "organization_spend_limit_exceeded",
                             "project_spend_limit_exceeded", "organization_usage_limit_exceeded"})


def _is_billing_error(resp: HttpResponse) -> bool:
    try:
        error = resp.json().get("error")
    except (AttributeError, ValueError):  # not JSON, or not an object
        return False
    if not isinstance(error, dict):
        return False
    return any(isinstance(v, str) and v in _BILLING_ERRORS for v in (error.get("type"), error.get("code")))


def _post(transport: HttpTransport, url: str, headers: dict[str, str], body: dict[str, Any],
          timeout: float) -> tuple[dict[str, Any], int]:
    started = time.monotonic()
    try:
        resp: HttpResponse = transport.request("POST", url, headers=headers, json=body, timeout=timeout)
    except TransportError as exc:
        raise LLMTransientError(f"network error: {exc}") from exc
    latency_ms = int((time.monotonic() - started) * 1000)
    if resp.status == 429 and _is_billing_error(resp):
        raise LLMError(f"HTTP 429 (billing or spend limit, retrying will not help): {resp.text(300)}")
    if is_transient_status(resp.status) or resp.status == 529:  # 529 = Anthropic "overloaded"
        raise LLMTransientError(f"HTTP {resp.status}: {resp.text(200)}",
                                retry_after=parse_retry_after(resp.headers.get("retry-after")))
    if resp.status >= 400:
        raise LLMError(f"HTTP {resp.status}: {resp.text(300)}")
    data = resp.json()
    if not isinstance(data, dict):
        raise LLMInvalidOutput("response is not a JSON object")
    return data, latency_ms


def _loads_object(text: str) -> dict[str, Any]:
    try:
        value = json.loads(text)
    except (TypeError, ValueError) as exc:
        raise LLMInvalidOutput(f"model output is not valid JSON: {str(text)[:200]!r}") from exc
    if not isinstance(value, dict):
        raise LLMInvalidOutput("model output is not a JSON object")
    return value


class OpenAIProvider:
    name = "openai"

    def __init__(self, api_key: str, model: str, transport: HttpTransport, *, timeout: float = 30.0,
                 temperature: float | None = None, base_url: str = "https://api.openai.com/v1") -> None:
        self.api_key, self.model, self.transport = api_key, model, transport
        self.timeout, self.temperature, self.base_url = timeout, temperature, base_url.rstrip("/")

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

    def complete_json(self, *, system: str, user: str, schema: dict[str, Any], schema_name: str) -> LLMResult:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": schema_name, "schema": schema, "strict": True}},
        }
        if self.temperature is not None:  # some models reject a temperature parameter: only send if set
            body["temperature"] = self.temperature
        data, latency = _post(self.transport, f"{self.base_url}/chat/completions", self._headers(), body,
                              self.timeout)
        choice = (data.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        if message.get("refusal"):
            raise LLMRefusal(str(message["refusal"])[:300])
        if choice.get("finish_reason") == "length":
            raise LLMInvalidOutput("output was cut off by the token limit")
        usage = data.get("usage") or {}
        return LLMResult(data=_loads_object(message.get("content") or ""), provider=self.name,
                         model=str(data.get("model", self.model)), latency_ms=latency,
                         input_tokens=usage.get("prompt_tokens"), output_tokens=usage.get("completion_tokens"))


    def next_turn(
        self, *, system: str, question: str, tools: tuple[ToolDefinition, ...],
        history: tuple[ToolExchange, ...],
    ) -> ModelTurn:
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": question},
        ]
        for exchange in history:
            messages.append({
                "role": "assistant", "content": exchange.turn.text or None,
                "tool_calls": [
                    {
                        "id": call.id, "type": "function",
                        "function": {"name": call.name, "arguments": json.dumps(call.arguments)},
                    }
                    for call in exchange.turn.calls
                ],
            })
            for call, result in zip(exchange.turn.calls, exchange.results, strict=True):
                messages.append({
                    "role": "tool", "tool_call_id": call.id,
                    "content": json.dumps(result, ensure_ascii=False),
                })

        body: dict[str, Any] = {"model": self.model, "messages": messages}
        if tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool.name, "description": tool.description,
                        "parameters": tool.parameters,
                    },
                }
                for tool in tools
            ]
        if self.temperature is not None:
            body["temperature"] = self.temperature

        data, _ = _post(self.transport, f"{self.base_url}/chat/completions", self._headers(), body, self.timeout)
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise LLMInvalidOutput("missing tool response choice")
        choice = choices[0]
        message = choice.get("message")
        if not isinstance(message, dict):
            raise LLMInvalidOutput("missing tool response message")
        if message.get("refusal"):
            raise LLMRefusal("model refused the tool request")
        if choice.get("finish_reason") in {"length", "content_filter"}:
            raise LLMInvalidOutput("tool response was interrupted")

        text = message.get("content")
        raw_calls = message.get("tool_calls", [])
        if (text is not None and not isinstance(text, str)) or not isinstance(raw_calls, list):
            raise LLMInvalidOutput("malformed tool response message")

        calls: list[ToolCall] = []
        seen_ids: set[str] = set()
        for raw in raw_calls:
            if not isinstance(raw, dict) or raw.get("type") != "function":
                raise LLMInvalidOutput("malformed function call")
            call_id, function = raw.get("id"), raw.get("function")
            if not isinstance(call_id, str) or not call_id or call_id in seen_ids or not isinstance(function, dict):
                raise LLMInvalidOutput("malformed function call metadata")
            name = function.get("name")
            if not isinstance(name, str) or not name:
                raise LLMInvalidOutput("missing function name")
            raw_arguments = function.get("arguments")
            try:
                arguments = json.loads(raw_arguments) if isinstance(raw_arguments, str) else None
            except json.JSONDecodeError:
                arguments = None
            if not isinstance(arguments, dict):
                arguments = {"_invalid_arguments": True}
            calls.append(ToolCall(call_id, name, arguments))
            seen_ids.add(call_id)
        return ModelTurn(text=text or "", calls=tuple(calls))


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, api_key: str, model: str, transport: HttpTransport, *, timeout: float = 30.0,
                 temperature: float | None = None, max_tokens: int = 1024,
                 base_url: str = "https://api.anthropic.com/v1") -> None:
        self.api_key, self.model, self.transport = api_key, model, transport
        self.timeout, self.temperature, self.max_tokens = timeout, temperature, max_tokens
        self.base_url = base_url.rstrip("/")

    def _headers(self) -> dict[str, str]:
        return {"x-api-key": self.api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"}

    def complete_json(self, *, system: str, user: str, schema: dict[str, Any], schema_name: str) -> LLMResult:
        body: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": user}],
            "output_config": {"format": {"type": "json_schema", "schema": schema}},  # native JSON outputs
        }
        if self.temperature is not None:
            body["temperature"] = self.temperature
        data, latency = _post(self.transport, f"{self.base_url}/messages", self._headers(), body, self.timeout)
        stop_reason = data.get("stop_reason")
        if stop_reason == "refusal":
            raise LLMRefusal("model refused")
        if stop_reason == "max_tokens":
            raise LLMInvalidOutput(f"output was cut off at max_tokens={self.max_tokens}")
        text = next((b.get("text") for b in data.get("content") or [] if b.get("type") == "text"), None)
        if text is None:
            raise LLMInvalidOutput("no text block in response")
        usage = data.get("usage") or {}
        return LLMResult(data=_loads_object(text), provider=self.name, model=str(data.get("model", self.model)),
                         latency_ms=latency, input_tokens=usage.get("input_tokens"),
                         output_tokens=usage.get("output_tokens"))


class OllamaProvider:
    """Local models. Good for development without API costs; quality differs from hosted models."""

    name = "ollama"

    def __init__(self, model: str, transport: HttpTransport, *, base_url: str = "http://localhost:11434",
                 timeout: float = 120.0, temperature: float | None = 0.0) -> None:
        self.model, self.transport, self.base_url = model, transport, base_url.rstrip("/")
        self.timeout, self.temperature = timeout, temperature

    def complete_json(self, *, system: str, user: str, schema: dict[str, Any], schema_name: str) -> LLMResult:
        body: dict[str, Any] = {
            "model": self.model, "stream": False, "format": schema,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        if self.temperature is not None:
            body["options"] = {"temperature": self.temperature}
        data, latency = _post(self.transport, f"{self.base_url}/api/chat", {"Content-Type": "application/json"},
                              body, self.timeout)
        if data.get("done_reason") == "length":
            raise LLMInvalidOutput("output was cut off by the token limit")
        content = (data.get("message") or {}).get("content") or ""
        return LLMResult(data=_loads_object(content), provider=self.name, model=self.model, latency_ms=latency,
                         input_tokens=data.get("prompt_eval_count"), output_tokens=data.get("eval_count"))

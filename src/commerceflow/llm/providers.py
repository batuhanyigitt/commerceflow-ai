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


def _post(transport: HttpTransport, url: str, headers: dict[str, str], body: dict[str, Any],
          timeout: float) -> tuple[dict[str, Any], int]:
    started = time.monotonic()
    try:
        resp: HttpResponse = transport.request("POST", url, headers=headers, json=body, timeout=timeout)
    except TransportError as exc:
        raise LLMTransientError(f"network error: {exc}") from exc
    latency_ms = int((time.monotonic() - started) * 1000)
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

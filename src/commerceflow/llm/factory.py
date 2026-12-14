"""Build the configured provider. The rest of the code never checks which vendor it is talking to."""

from __future__ import annotations

from commerceflow.config import Settings
from commerceflow.http import HttpTransport, HttpxTransport
from commerceflow.llm.base import LLMProvider
from commerceflow.llm.fake import FakeProvider
from commerceflow.llm.providers import AnthropicProvider, OllamaProvider, OpenAIProvider

REQUIRED = {
    "openai": ("openai_api_key", "llm_model"),
    "anthropic": ("anthropic_api_key", "llm_model"),
    "ollama": ("llm_model",),
}


def build_provider(settings: Settings, transport: HttpTransport | None = None) -> LLMProvider:
    kind = settings.llm_provider
    if kind == "fake":
        return FakeProvider()
    if kind == "baseline":
        from commerceflow.evals.baselines import BaselineProvider

        return BaselineProvider()
    if kind not in REQUIRED:
        raise RuntimeError(f"unknown LLM_PROVIDER '{kind}' (fake | baseline | openai | anthropic | ollama)")
    settings.require(*REQUIRED[kind])  # fail fast, before anything touches the network
    http = transport or HttpxTransport()
    if kind == "openai":
        return OpenAIProvider(settings.openai_api_key, settings.llm_model, http,
                              timeout=settings.llm_timeout_s, temperature=settings.llm_temperature)
    if kind == "anthropic":
        return AnthropicProvider(settings.anthropic_api_key, settings.llm_model, http,
                                 timeout=settings.llm_timeout_s, temperature=settings.llm_temperature,
                                 max_tokens=settings.llm_max_tokens)
    # ollama: local models can take a while to load on first use
    return OllamaProvider(settings.llm_model, http, base_url=settings.ollama_base_url,
                          timeout=max(settings.llm_timeout_s, 60.0), temperature=settings.llm_temperature)

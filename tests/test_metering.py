"""Every LLM call is recorded, and the configured provider is built from settings."""

from decimal import Decimal

import pytest

from commerceflow.config import Settings
from commerceflow.llm.factory import build_provider
from commerceflow.llm.fake import FakeProvider
from commerceflow.llm.metering import MeteredProvider, Pricing
from commerceflow.llm.providers import AnthropicProvider, OllamaProvider, OpenAIProvider
from commerceflow.store.memory import InMemoryStore
from commerceflow.testing import ScriptedTransport


def test_metered_provider_records_success_and_failure():
    store = InMemoryStore()
    ok = MeteredProvider(FakeProvider(lambda s, u, n: {"ok": True}), store, "ping",
                         Pricing(input_per_mtok=Decimal("1.0"), output_per_mtok=Decimal("2.0")))
    ok.complete_json(system="s" * 400, user="u" * 400, schema={}, schema_name="ping")
    failing = MeteredProvider(FakeProvider(lambda s, u, n: TimeoutError("slow")), store, "ping")
    with pytest.raises(TimeoutError):
        failing.complete_json(system="s", user="u", schema={}, schema_name="ping")
    calls = store.list_llm_calls()
    assert [c.outcome for c in calls] == ["TimeoutError", "ok"]  # newest first
    assert (calls[1].input_tokens, calls[1].output_tokens) == (200, 3)  # the fake's rough token counts
    assert calls[1].cost_estimate == Decimal("0.000206")  # (200 x 1.0 + 3 x 2.0) / 1,000,000
    assert calls[0].cost_estimate is None and calls[0].error == "slow"


def test_cost_is_unknown_without_prices():
    assert Pricing().estimate(1000, 200) is None                                   # not guessed
    assert Pricing(Decimal("1"), Decimal("2")).estimate(None, 200) is None         # no token count


@pytest.mark.parametrize(("env", "expected"), [
    ({}, FakeProvider),
    ({"LLM_PROVIDER": "openai", "LLM_MODEL": "m", "OPENAI_API_KEY": "k"}, OpenAIProvider),
    ({"LLM_PROVIDER": "anthropic", "LLM_MODEL": "m", "ANTHROPIC_API_KEY": "k"}, AnthropicProvider),
    ({"LLM_PROVIDER": "ollama", "LLM_MODEL": "m"}, OllamaProvider),
])
def test_factory_builds_the_configured_provider(env, expected):
    assert isinstance(build_provider(Settings.from_env(env), ScriptedTransport()), expected)


def test_factory_fails_fast_without_a_key_or_with_an_unknown_provider():
    with pytest.raises(RuntimeError, match="OPENAI_API_KEY"):
        build_provider(Settings.from_env({"LLM_PROVIDER": "openai", "LLM_MODEL": "m"}))
    with pytest.raises(RuntimeError, match="unknown LLM_PROVIDER"):
        build_provider(Settings.from_env({"LLM_PROVIDER": "gemini"}))

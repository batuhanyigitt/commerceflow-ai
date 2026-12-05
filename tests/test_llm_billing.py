"""OpenAI uses HTTP 429 for two different things: "slow down" and "out of money". Only the first is retried."""

import pytest

from commerceflow.llm.base import LLMError, LLMTransientError
from commerceflow.llm.providers import OpenAIProvider
from commerceflow.testing import ScriptedTransport, json_response

SCHEMA = {"type": "object", "additionalProperties": False, "required": ["ok"],
          "properties": {"ok": {"type": "boolean"}}}


def call(response):
    provider = OpenAIProvider("k", "m", ScriptedTransport(script=[response]))
    return provider.complete_json(system="s", user="u", schema=SCHEMA, schema_name="ping")


@pytest.mark.parametrize("error", [
    {"type": "insufficient_quota", "code": "insufficient_quota", "message": "You exceeded your current quota"},
    {"type": "insufficient_quota", "code": "credit_balance_exhausted", "message": "No credits remaining"},
    {"type": "insufficient_quota", "code": "project_spend_limit_exceeded", "message": "Spend limit reached"},
])
def test_out_of_credit_is_permanent(error):
    with pytest.raises(LLMError, match="billing"):
        call(json_response({"error": error}, status=429))


def test_a_real_rate_limit_is_still_transient():
    slow_down = json_response({"error": {"type": "rate_limit_error", "code": "rate_limit_exceeded",
                                         "message": "Rate limit reached"}}, status=429, headers={"Retry-After": "2"})
    with pytest.raises(LLMTransientError) as exc:
        call(slow_down)
    assert exc.value.retry_after == 2.0


def test_a_429_without_a_json_body_is_treated_as_a_rate_limit():
    with pytest.raises(LLMTransientError):
        call(json_response("too many requests", status=429))

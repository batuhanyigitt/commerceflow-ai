"""The three adapters against scripted HTTP responses: request shape, parsing and error mapping."""

import json
import random
from datetime import UTC, datetime

import pytest

from commerceflow.http import TransportError, TransportTimeout
from commerceflow.jobs.retry import RetryPolicy
from commerceflow.jobs.worker import Worker
from commerceflow.llm.base import LLMError, LLMInvalidOutput, LLMRefusal, LLMTransientError
from commerceflow.llm.fake import FakeProvider
from commerceflow.llm.providers import AnthropicProvider, OllamaProvider, OpenAIProvider
from commerceflow.store.base import NewJob
from commerceflow.store.memory import InMemoryStore
from commerceflow.testing import ScriptedTransport, json_response

SCHEMA = {"type": "object", "additionalProperties": False, "required": ["ok"],
          "properties": {"ok": {"type": "boolean"}}}


def call(provider):
    return provider.complete_json(system="sys", user="usr", schema=SCHEMA, schema_name="ping")


# --- OpenAI --------------------------------------------------------------------------------------

def openai_ok(content='{"ok": true}', finish_reason="stop", **message):
    return json_response({"model": "m-2026", "usage": {"prompt_tokens": 11, "completion_tokens": 3},
                          "choices": [{"finish_reason": finish_reason,
                                       "message": {"role": "assistant", "content": content, **message}}]})


def test_openai_request_shape_and_parsing():
    transport = ScriptedTransport(script=[openai_ok()])
    result = call(OpenAIProvider("sk-test", "m", transport))
    req = transport.requests[0]
    assert req.url == "https://api.openai.com/v1/chat/completions"
    assert req.headers["Authorization"] == "Bearer sk-test"
    assert req.json["response_format"]["json_schema"] == {"name": "ping", "schema": SCHEMA, "strict": True}
    assert "temperature" not in req.json          # only sent when configured
    assert result.data == {"ok": True} and result.input_tokens == 11 and result.model == "m-2026"


def test_openai_refusal_truncation_and_invalid_json():
    with pytest.raises(LLMRefusal):
        call(OpenAIProvider("k", "m", ScriptedTransport(script=[openai_ok(content=None, refusal="I can't")])))
    with pytest.raises(LLMInvalidOutput, match="cut off"):
        call(OpenAIProvider("k", "m", ScriptedTransport(script=[openai_ok(content='{"ok": tr',
                                                                          finish_reason="length")])))
    with pytest.raises(LLMInvalidOutput):
        call(OpenAIProvider("k", "m", ScriptedTransport(script=[openai_ok(content="not json")])))


def test_http_errors_are_classified():
    rate_limited = json_response({"error": "slow down"}, status=429, headers={"Retry-After": "4"})
    with pytest.raises(LLMTransientError) as exc:
        call(OpenAIProvider("k", "m", ScriptedTransport(script=[rate_limited])))
    assert exc.value.retry_after == 4.0
    with pytest.raises(LLMTransientError):
        call(OpenAIProvider("k", "m", ScriptedTransport(script=[TransportTimeout("read timeout")])))
    with pytest.raises(LLMError) as exc2:
        call(OpenAIProvider("bad", "m", ScriptedTransport(script=[json_response({"error": "x"}, status=401)])))
    assert not isinstance(exc2.value, LLMTransientError)  # a wrong key never fixes itself


# --- Anthropic -----------------------------------------------------------------------------------

def anthropic_response(text='{"ok": true}', stop_reason="end_turn"):
    return json_response({"model": "a-1", "stop_reason": stop_reason,
                          "usage": {"input_tokens": 20, "output_tokens": 5},
                          "content": [{"type": "text", "text": text}]})


def test_anthropic_uses_native_json_outputs():
    transport = ScriptedTransport(script=[anthropic_response()])
    result = call(AnthropicProvider("key", "a", transport))
    req = transport.requests[0]
    assert req.url == "https://api.anthropic.com/v1/messages"
    assert req.headers["x-api-key"] == "key" and req.headers["anthropic-version"] == "2023-06-01"
    assert req.json["output_config"] == {"format": {"type": "json_schema", "schema": SCHEMA}}
    assert req.json["system"] == "sys" and "tools" not in req.json
    assert result.data == {"ok": True} and result.output_tokens == 5


def test_anthropic_refusal_truncation_and_overload():
    with pytest.raises(LLMRefusal):
        call(AnthropicProvider("k", "a", ScriptedTransport(script=[anthropic_response("", "refusal")])))
    with pytest.raises(LLMInvalidOutput, match="max_tokens"):
        call(AnthropicProvider("k", "a", ScriptedTransport(script=[anthropic_response('{"ok"', "max_tokens")])))
    with pytest.raises(LLMTransientError):
        call(AnthropicProvider("k", "a", ScriptedTransport(script=[json_response({}, status=529)])))


# --- Ollama -------------------------------------------------------------------------------------

def test_ollama_sends_schema_as_format():
    transport = ScriptedTransport(script=[json_response(
        {"message": {"content": json.dumps({"ok": True})}, "done_reason": "stop",
         "prompt_eval_count": 30, "eval_count": 4})])
    result = call(OllamaProvider("local-model", transport))
    req = transport.requests[0]
    assert req.url == "http://localhost:11434/api/chat"
    assert req.json["format"] == SCHEMA and req.json["stream"] is False
    assert req.json["options"] == {"temperature": 0.0}
    assert result.data == {"ok": True} and result.input_tokens == 30


def test_ollama_missing_model_is_permanent_and_not_running_is_transient():
    missing = json_response({"error": "model 'local-model' not found"}, status=404)
    with pytest.raises(LLMError, match="not found"):
        call(OllamaProvider("local-model", ScriptedTransport(script=[missing])))
    with pytest.raises(LLMTransientError):
        call(OllamaProvider("local-model", ScriptedTransport(script=[TransportError("connection refused")])))


# --- the worker already knows what to do with these errors ------------------------------------

def test_worker_honours_an_llm_rate_limit():
    store = InMemoryStore()
    now = datetime(2026, 12, 11, 9, 0, tzinfo=UTC)
    store.enqueue_job(NewJob("ask_llm", {}), run_after=now)
    llm = FakeProvider(responder=lambda *_: LLMTransientError("HTTP 429", retry_after=30))

    def ask_llm(_payload):
        llm.complete_json(system="s", user="u", schema=SCHEMA, schema_name="ping")

    worker = Worker(store, {"ask_llm": ask_llm}, policy=RetryPolicy(), worker_id="w",
                    clock=lambda: now, rng=random.Random(0))
    outcome = worker.run_once()
    assert (outcome.outcome, outcome.retry_in_s) == ("retry", 30)  # the provider's Retry-After, not a guess

"""The provider-neutral contract: error types, the strict-schema helper and the fake provider."""

import json
from typing import Literal

import pytest
from pydantic import BaseModel, Field

from commerceflow.jobs.retry import PermanentError, TransientError
from commerceflow.llm.base import LLMError, LLMInvalidOutput, LLMRefusal, LLMTransientError, provider_schema
from commerceflow.llm.fake import FakeProvider


def test_error_types_plug_into_the_worker_retry_rules():
    assert issubclass(LLMTransientError, TransientError)   # rate limit, overload -> worker retries
    for permanent in (LLMError, LLMRefusal, LLMInvalidOutput):
        assert issubclass(permanent, PermanentError)       # retrying would not help -> dead-letter


def test_provider_schema_is_strict_and_self_contained():
    class Inner(BaseModel):
        field: str = Field(max_length=10)

    class Outer(BaseModel):
        action: Literal["a", "b"]
        items: list[Inner] = Field(max_length=3)

    schema = provider_schema(Outer)
    text = json.dumps(schema)
    assert "$ref" not in text and "$defs" not in text and "maxLength" not in text
    assert schema["additionalProperties"] is False and schema["required"] == ["action", "items"]
    assert schema["properties"]["items"]["items"]["additionalProperties"] is False
    assert schema["properties"]["action"]["enum"] == ["a", "b"]


def test_field_names_that_look_like_keywords_are_kept():
    class Item(BaseModel):
        title: str = Field(max_length=50)
        format: str

    schema = provider_schema(Item)
    assert set(schema["properties"]) == {"title", "format"}
    assert schema["required"] == ["title", "format"]
    assert "maxLength" not in schema["properties"]["title"]  # the keyword is still stripped


def test_fake_provider_records_calls_and_scripts_answers():
    fake = FakeProvider(responder=lambda system, user, name: {"ok": True, "echo": user})
    result = fake.complete_json(system="sys", user="hello", schema={}, schema_name="ping")
    assert result.data == {"ok": True, "echo": "hello"} and result.provider == "fake"
    assert [(c.user, c.schema_name) for c in fake.calls] == [("hello", "ping")]


def test_fake_provider_can_fail_on_purpose():
    fake = FakeProvider(responder=lambda *_: LLMTransientError("HTTP 429", retry_after=3))
    with pytest.raises(LLMTransientError) as exc:
        fake.complete_json(system="s", user="u", schema={}, schema_name="x")
    assert exc.value.retry_after == 3

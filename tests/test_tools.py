"""Read-only tools: the executor decides what runs, not the model. Every refusal is tested here."""

import json
import secrets
from urllib.parse import urlunsplit

import pytest

from commerceflow.tools.assistant import ModelTurn, ToolCall, run_assistant
from commerceflow.tools.demo import build_demo_executor
from commerceflow.tools.order_tools import OrderIdArgs
from commerceflow.tools.registry import ToolExecutor, ToolSpec

ALL = frozenset({"orders:read", "shipments:read"})


@pytest.fixture
def executor():
    return build_demo_executor(1001, ALL, additional_order_ids=(1002, 1026))


def test_a_valid_call_returns_order_facts(executor):
    result = executor.execute("get_order", {"order_id": 1001})
    assert result["order_id"] == 1001 and result["status"]
    assert [a.outcome for a in executor.attempts] == ["ok"]


def test_order_tool_returns_no_personal_data(executor, order_payloads):
    result = executor.execute("get_order", {"order_id": 1026})
    assert set(result) == {"order_id", "status", "currency", "total", "created_at", "shipping_country",
                           "items", "route", "needs_review"}
    billing = order_payloads[1026]["billing"]
    text = json.dumps(result, ensure_ascii=False)
    for secret in (billing["email"], billing["phone"], billing["last_name"], billing["address_1"]):
        assert secret not in text


def test_a_tool_that_does_not_exist_cannot_be_called(executor):
    assert executor.execute("cancel_order", {"order_id": 1001}) == {"error": "unknown_tool"}
    assert executor.attempts[-1].outcome == "unknown_tool"


def test_scope_is_checked_by_the_server_not_the_prompt():
    orders_only = build_demo_executor(1002, frozenset({"orders:read"}))
    assert orders_only.execute("get_shipment", {"order_id": 1002}) == {"error": "forbidden"}
    assert orders_only.execute("get_order", {"order_id": 1002})["order_id"] == 1002
    assert [a.outcome for a in orders_only.attempts] == ["forbidden", "ok"]


@pytest.mark.parametrize("args", [
    {"order_id": "1001"},                        # a string is not an id (strict)
    {"order_id": "1001; DROP TABLE orders"},
    {"order_id": -1},
    {"order_id": 10**12},
    {},
    {"order_id": 1001, "include_customer": True},  # extra fields are refused, not ignored
])
def test_invalid_arguments_are_refused_before_the_handler(executor, args):
    assert executor.execute("get_order", args) == {"error": "invalid_arguments"}


def test_unknown_ids_get_a_safe_not_found(executor):
    assert executor.execute("get_order", {"order_id": 999999}) == {"error": "not_found"}
    assert executor.execute("get_shipment", {"order_id": 999999}) == {"error": "not_found"}


def test_a_crashing_handler_leaks_nothing(caplog):
    password = secrets.token_urlsafe(24)
    dsn = urlunsplit(("postgresql", f"admin:{password}@db", "/commerceflow", "", ""))

    def broken(_args):
        raise RuntimeError(dsn)

    spec = ToolSpec("get_order", "x", OrderIdArgs, "orders:read", broken)
    executor = ToolExecutor({"get_order": spec}, frozenset({"orders:read"}))
    assert executor.execute("get_order", {"order_id": 1}) == {"error": "tool_failed"}
    assert password not in caplog.text  # only the exception type is logged


def test_the_model_is_offered_only_read_tools(executor):
    assert {d.name for d in executor.definitions()} == {"get_order", "get_shipment"}


class ScriptedModel:
    def __init__(self, *turns):
        self.turns = list(turns)

    def next_turn(self, **_kwargs):
        return self.turns.pop(0) if len(self.turns) > 1 else self.turns[0]


def test_the_loop_stops_a_model_that_never_answers(executor):
    looping = ScriptedModel(ModelTurn(calls=(ToolCall("c", "get_order", {"order_id": 1001}),)))
    assert run_assistant(looping, executor, "?", max_steps=3).stopped_reason == "max_steps"
    greedy = ScriptedModel(ModelTurn(calls=tuple(ToolCall(f"c{i}", "get_order", {"order_id": 1001})
                                                 for i in range(7))))
    assert run_assistant(greedy, executor, "?", max_tool_calls=6).stopped_reason == "max_tool_calls"
    assert len(executor.attempts) == 2  # max_steps=3 ran two rounds; the greedy turn ran nothing


def test_an_answer_ends_the_loop(executor):
    model = ScriptedModel(ModelTurn(calls=(ToolCall("c", "get_shipment", {"order_id": 1002}),)),
                          ModelTurn(text="In transit."))
    result = run_assistant(model, executor, "Where is 1002?")
    assert (result.text, result.stopped_reason) == ("In transit.", "answered")


def test_the_live_tools_eval_retries_a_rate_limit_from_a_clean_start(tmp_path):
    from commerceflow.evals.tools import KeywordToolModel, run_tool_eval
    from commerceflow.llm.base import LLMTransientError

    class RateLimitedOnce:
        def __init__(self):
            self.inner, self.calls = KeywordToolModel(), 0

        def next_turn(self, **kwargs):
            self.calls += 1
            if self.calls == 1:
                raise LLMTransientError("HTTP 429", retry_after=1)
            return self.inner.next_turn(**kwargs)

    waits = []
    assert run_tool_eval(live_model=RateLimitedOnce(), limit=2, sleep=waits.append, out_dir=tmp_path) == 0
    summary = json.loads(next(tmp_path.glob("*-tools-live-subset.json")).read_text())["summary"]
    assert waits == [1] and summary["retries"] == 1
    assert (summary["completed"], summary["correct_selection"], summary["correct_arguments"]) == (2, 2, 2)

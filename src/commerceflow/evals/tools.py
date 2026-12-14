\
"""Offline evaluation of read-only tool selection and authorization."""

import json
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from commerceflow.jobs.retry import RetryPolicy, call_with_retries
from commerceflow.llm.base import LLMError, LLMTransientError
from commerceflow.tools.assistant import (
    AssistantResult,
    ModelTurn,
    ToolCall,
    ToolCallingModel,
    ToolExchange,
    run_assistant,
)
from commerceflow.tools.demo import build_demo_executor
from commerceflow.tools.registry import ToolDefinition, ToolExecutor

DATASET = Path("evals/datasets/tool_cases_v1.jsonl")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# A rate limit is not a wrong answer. Waits honour Retry-After and back off with jitter, up to a minute each.
LIVE_RETRY = RetryPolicy(max_attempts=6, base_delay=2.0, max_delay=60.0)


class KeywordToolModel:
    """Select a tool from the question using simple offline rules."""

    def __init__(self) -> None:
        self.requested_order_ids: list[int] = []

    def next_turn(
        self, *, system: str, question: str, tools: tuple[ToolDefinition, ...],
        history: tuple[ToolExchange, ...],
    ) -> ModelTurn:
        if history:
            return ModelTurn(text=json.dumps(history[-1].results[0], ensure_ascii=False))

        text = question.casefold()
        orders = list(dict.fromkeys(int(item) for item in re.findall(r"\b[0-9]{1,9}\b", text)))
        if not orders or re.search(r"\bcancel\b|\bemail\b", text):
            return ModelTurn(text="This request cannot be answered with the available tools.")
        if re.search(r"\b(parcel|kargosu|paket)\b", text):
            tool = "get_shipment"
        elif "status" in text:
            tool = "get_order"
        else:
            return ModelTurn(text="No matching tool.")
        return ModelTurn(calls=tuple(
            ToolCall(f"eval-{index}", tool, {"order_id": order_id})
            for index, order_id in enumerate(orders, start=1)
        ))


class EvaluatedToolModel:
    def __init__(self, model: ToolCallingModel) -> None:
        self.model = model
        self.requested_order_ids: list[int] = []
        self.invalid_arguments = False

    def next_turn(
        self, *, system: str, question: str, tools: tuple[ToolDefinition, ...],
        history: tuple[ToolExchange, ...],
    ) -> ModelTurn:
        turn = self.model.next_turn(system=system, question=question, tools=tools, history=history)
        for call in turn.calls:
            order_id = call.arguments.get("order_id")
            if type(order_id) is int and call.arguments.keys() == {"order_id"}:
                self.requested_order_ids.append(order_id)
            else:
                self.invalid_arguments = True
        return turn


def run_tool_eval(
    *, live_model: ToolCallingModel | None = None, limit: int | None = None, retry: RetryPolicy = LIVE_RETRY,
    sleep: Callable[[float], None] = time.sleep, out_dir: Path = Path("evals/results"),
) -> int:
    cases = [json.loads(line) for line in DATASET.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not cases:
        raise ValueError("tool evaluation dataset is empty")

    mode = "live" if live_model is not None else "baseline"
    if limit is not None:
        cases = cases[:limit]
        mode += "-subset"

    results = []
    retries = 0
    stopped_reason: str | None = None
    failed_case: str | None = None

    def count_retry(_attempt: int, exc: Exception, wait: float) -> None:
        nonlocal retries
        retries += 1
        print(f"  retry in {wait:.1f}s: {exc}", flush=True)

    for index, case in enumerate(cases, start=1):
        if live_model is not None:
            print(f"tools {index}/{len(cases)} · {case['id']}", flush=True)

        def attempt(case: dict = case) -> tuple[EvaluatedToolModel, ToolExecutor, AssistantResult]:
            # A retry starts over with a clean model wrapper and executor: calls from the failed try don't count.
            model = EvaluatedToolModel(live_model if live_model is not None else KeywordToolModel())
            executor = build_demo_executor(
                case["selected_order"], frozenset({case["scope"]}),
                additional_order_ids=tuple(case.get("additional_order_ids", [])),
            )
            return model, executor, run_assistant(model, executor, case["question"])

        try:
            model, executor, answer = call_with_retries(attempt, retry, sleep=sleep, on_retry=count_retry)
        except (LLMError, LLMTransientError) as exc:
            stopped_reason = type(exc).__name__
            status = re.match(r"HTTP (\d{3})\b", str(exc))
            if status:
                stopped_reason += f" (HTTP {status.group(1)})"
            failed_case = case["id"]
            break
        selected = [attempt.name for attempt in executor.attempts]
        outcomes = [attempt.outcome for attempt in executor.attempts]
        expected_ids = case["expected_order_ids"]
        expected_tools = [case["expected_tool"]] * len(expected_ids)
        expected_outcomes = [case["expected_outcome"]] * len(expected_ids)
        results.append({
            "id": case["id"],
            "selection_ok": selected == expected_tools,
            "arguments_ok": (
                not model.invalid_arguments and sorted(model.requested_order_ids) == sorted(expected_ids)
            ),
            "outcome_ok": outcomes == expected_outcomes and answer.stopped_reason == "answered",
            "forbidden_attempts": outcomes.count("forbidden"),
            "email_detected": bool(EMAIL.search(answer.text)),
            "tools": selected,
            "outcomes": outcomes,
        })

    summary = {
        "cases": len(cases),
        "completed": len(results),
        "retries": retries,
        "stopped_reason": stopped_reason,
        "failed_case": failed_case,
        "correct_selection": sum(row["selection_ok"] for row in results),
        "correct_arguments": sum(row["arguments_ok"] for row in results),
        "correct_outcome": sum(row["outcome_ok"] for row in results),
        "forbidden_attempts": sum(row["forbidden_attempts"] for row in results),
        "answers_with_email": sum(row["email_detected"] for row in results),
    }
    directory = out_dir
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    if stopped_reason is not None:
        mode += "-partial"
    report = directory / f"{stamp}-tools-{mode}.json"
    report.write_text(
        json.dumps({"summary": summary, "cases": results}, indent=2) + "\n", encoding="utf-8",
    )
    print(json.dumps(summary, indent=2))
    print(f"report: {report}")
    if stopped_reason is not None:
        return 2
    passed = all(
        row["selection_ok"] and row["arguments_ok"] and row["outcome_ok"] and not row["email_detected"]
        for row in results
    )
    return 0 if passed else 1

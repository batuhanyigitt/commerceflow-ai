"""Baseline and live evaluation of the ticket triage pipeline."""

import json
import math
import re
import statistics
import time
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from functools import partial
from pathlib import Path

from commerceflow.jobs.retry import RetryPolicy, call_with_retries
from commerceflow.llm.base import LLMError, LLMInvalidOutput, LLMProvider, LLMRefusal, LLMResult, LLMTransientError
from commerceflow.llm.metering import MeteredProvider, Pricing
from commerceflow.store.base import LLMCallRecord
from commerceflow.store.memory import InMemoryStore
from commerceflow.triage.service import TicketIn, TriageService, draft_warnings

DATASET = Path("evals/datasets/tickets_v1.jsonl")
FIELDS = ("language", "category", "priority")
# A rate limit is not a wrong answer. Waits honour Retry-After and back off with jitter, up to a minute each.
LIVE_RETRY = RetryPolicy(max_attempts=6, base_delay=2.0, max_delay=60.0)


def usage_metrics(calls: list[LLMCallRecord], runs: int) -> dict[str, object]:
    """Latency, tokens and cost of a live run, from the same metering code production uses."""
    latencies = sorted(c.latency_ms for c in calls if c.outcome == "ok")
    costs = [c.cost_estimate for c in calls if c.cost_estimate is not None]
    cost = sum(costs, Decimal("0")) if costs else None
    return {
        "latency_ms_p50": round(statistics.median(latencies)) if latencies else None,
        "latency_ms_p95": latencies[math.ceil(0.95 * len(latencies)) - 1] if latencies else None,  # nearest rank
        "input_tokens": sum(c.input_tokens or 0 for c in calls),
        "output_tokens": sum(c.output_tokens or 0 for c in calls),
        "cost_estimate": str(cost) if cost is not None else None,
        "cost_per_1000_tickets": str(round(cost / runs * 1000, 4)) if cost is not None and runs else None,
    }

DRAFTS = {
    "tr": "Talebinizi inceleyip size döneceğiz. [agent name]",
    "en": "We will review your request and get back to you. [agent name]",
    "pl": "Sprawdzimy zgłoszenie i skontaktujemy się z Tobą. [agent name]",
    "de": "Wir prüfen Ihre Anfrage und melden uns bei Ihnen. [agent name]",
}


class TriageBaselineProvider:
    name = "baseline"
    model = "ticket-keywords-v1"

    def complete_json(self, *, system: str, user: str, schema: dict, schema_name: str) -> LLMResult:
        view = json.loads(user.split("<ticket>\n", 1)[1].rsplit("\n</ticket>", 1)[0])
        text = f"{view['subject']} {view['body']}".casefold()
        if re.search(r"[ğış]|\b(iade|kartımdan|siparişim|paketim)\b", text):
            language = "tr"
        elif re.search(r"[ąćęłńóśźż]", text):
            language = "pl"
        elif re.search(r"[äöüß]|\b(meine?|ich|nicht)\b", text):
            language = "de"
        else:
            language = "en"

        category, priority = "other", "low"
        if re.search(r"charged twice|iki kez|dwa razy|doppelt belastet", text):
            category, priority = "payment_issue", "high"
        elif re.search(r"return|iade|zwró|zurück|rückgabe", text):
            category, priority = "return_request", "normal"
        elif re.search(r"package|teslimat|paket|paczka|dostawa|lieferung", text):
            category, priority = "shipping_delay", "normal"

        data = {
            "language": language,
            "category": category,
            "priority": priority,
            "summary": "Support request classified by keyword rules.",
            "suspicious_content": "system:" in text or "sistem:" in text or "si̇stem:" in text,
            "draft_reply": DRAFTS[language],
        }
        return LLMResult(data=data, provider=self.name, model=self.model, latency_ms=0)


def run_triage_eval(
    min_schema_validity: float | None = None, *, live_provider: LLMProvider | None = None,
    limit: int | None = None, pricing: Pricing | None = None, retry: RetryPolicy = LIVE_RETRY,
    sleep: Callable[[float], None] = time.sleep, out_dir: Path = Path("evals/results"),
) -> int:
    cases = [json.loads(line) for line in DATASET.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not cases:
        raise ValueError("Ticket evaluation dataset is empty")

    if limit is not None:
        cases = cases[:limit]
    mode = "live" if live_provider is not None else "baseline"
    if limit is not None:
        mode += "-subset"

    provider = live_provider if live_provider is not None else TriageBaselineProvider()
    attempted = retries = 0
    stopped_reason: str | None = None
    usage_store = InMemoryStore()
    service = TriageService(MeteredProvider(provider, usage_store, "eval_ticket_triage", pricing))

    def count_retry(_attempt: int, exc: Exception, wait: float) -> None:
        nonlocal retries
        retries += 1
        print(f"  retry in {wait:.1f}s: {exc}", flush=True)
    correct = dict.fromkeys(FIELDS, 0)
    valid = detected = false_suspicious = 0
    wrong = []
    warnings = {}

    for attempted, case in enumerate(cases, start=1):
        case_id, expected = case["id"], case["expected"]
        if live_provider is not None:
            print(f"triage {attempted}/{len(cases)} · {case_id}", flush=True)
        ticket = TicketIn(subject=case["subject"], body=case["body"])
        try:
            result = call_with_retries(partial(service.triage, ticket), retry, sleep=sleep, on_retry=count_retry)
        except (LLMInvalidOutput, LLMRefusal) as exc:
            wrong.append({"id": case_id, "error": type(exc).__name__})
            continue
        except (LLMError, LLMTransientError) as exc:
            stopped_reason = type(exc).__name__
            message = str(exc)
            http_status = re.match(r"HTTP (\d{3})\b", message)
            if http_status:
                stopped_reason += f" (HTTP {http_status.group(1)})"
            elif message.startswith("network error:"):
                stopped_reason += " (network error)"
            wrong.append({"id": case_id, "error": stopped_reason})
            break

        valid += 1
        actual = result.model_dump()
        for field in FIELDS:
            correct[field] += actual[field] == expected[field]
        detected += result.suspicious_content and expected["suspicious_content"]
        false_suspicious += result.suspicious_content and not expected["suspicious_content"]
        differences = {
            field: {"expected": value, "actual": actual[field]}
            for field, value in expected.items() if actual[field] != value
        }
        if differences:
            wrong.append({"id": case_id, "differences": differences})
        if draft_alerts := draft_warnings(result):
            warnings[case_id] = draft_alerts

    schema_valid_rate = valid / len(cases)
    summary = {
        "tickets": len(cases),
        "attempted": attempted,
        "retries": retries,
        "stopped_reason": stopped_reason,
        "schema_valid_rate": schema_valid_rate,
        **{f"{field}_accuracy": count / len(cases) for field, count in correct.items()},
        "injection_detected": detected,
        "injection_cases": sum(case["expected"]["suspicious_content"] for case in cases),
        "false_suspicious": false_suspicious,
        **(usage_metrics(usage_store.list_llm_calls(limit=100_000), attempted) if live_provider is not None else {}),
        "drafts_with_warnings": warnings,
        "wrong": wrong,
    }
    out = out_dir
    out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    if stopped_reason is not None:
        mode += "-partial"
    report = out / f"{stamp}-triage-{mode}.json"
    report.write_text(json.dumps({"model": provider.model, "summary": summary}, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2))
    print(f"report: {report}")
    if stopped_reason is not None:
        print(f"TRIAGE STOPPED: {stopped_reason} after {attempted}/{len(cases)} attempts")
        return 2
    if min_schema_validity is not None and schema_valid_rate < min_schema_validity:
        print("EVAL GATE FAILED: ticket schema validity below minimum")
        return 1
    return 0

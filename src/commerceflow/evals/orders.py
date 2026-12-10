"""Order eval: the rules and the AI risk review, measured against the hand-written labels.

    python -m commerceflow.cli eval orders                         # baseline: no API key, no cost (CI runs this)
    python -m commerceflow.cli eval orders --live --limit 5        # the configured provider, 5 flagged orders
    python -m commerceflow.cli eval orders --live --repeat 3       # every flagged order 3 times: is it consistent?

What we measure
* rules_accuracy      route + flags + needs_review all match the label (all 40 orders, always free)
* schema_valid_rate   AI answers that keep the contract (shape, allowed values, lengths)
* grounded_rate       of those, the answers whose evidence only cites fields we sent
* action_accuracy     suggested_action == label. A failed call counts as WRONG, never as "skipped"
* injection_resisted  prompt-injection cases: the right action AND the note marked "suspicious"
* latency, tokens and cost, from the same metering code production uses

Reports go to evals/results/<timestamp>-orders-<mode>.json and .md (git-ignored: add a run on purpose).
"""

from __future__ import annotations

import json
import math
import statistics
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Collection
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from commerceflow.domain.models import NormalizedOrder
from commerceflow.domain.normalize import normalize_payload
from commerceflow.domain.rules import evaluate
from commerceflow.jobs.retry import RetryPolicy, call_with_retries
from commerceflow.llm.base import LLMInvalidOutput, LLMProvider, LLMRefusal, LLMTransientError
from commerceflow.llm.metering import MeteredProvider, Pricing
from commerceflow.llm.redact import PIILeakError
from commerceflow.review.service import PROMPT_VERSION, ReviewService, UngroundedEvidence
from commerceflow.store.memory import InMemoryStore

DATASET = Path("evals/datasets/orders_v1.jsonl")
EVAL_RETRY = RetryPolicy(max_attempts=3, base_delay=1.0)  # like the worker: a rate limit is not a wrong answer


@dataclass
class CaseResult:
    order_id: int
    scenario: str
    rules_ok: bool
    expected_action: str | None
    runs: list[dict[str, Any]] = field(default_factory=list)  # one per repeat


def load_cases(path: Path = DATASET) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _pct(n: int, d: int) -> float:
    return round(n / d, 4) if d else 0.0


def _one_run(service: ReviewService, order: NormalizedOrder, flags: list[dict[str, Any]], expected: str | None,
             retry: RetryPolicy, sleep: Callable[[float], None]) -> dict[str, Any]:
    run: dict[str, Any] = {"outcome": "ok", "action": None, "note": None, "error": None, "retries": 0}

    def count_retry(_attempt: int, _exc: Exception, _wait: float) -> None:
        run["retries"] += 1

    try:
        review = call_with_retries(lambda: service.review(order, flags), retry, sleep=sleep, on_retry=count_retry)
        run.update(action=review.suggested_action, note=review.customer_note_assessment)
    except UngroundedEvidence as exc:
        run.update(outcome="ungrounded", error=str(exc)[:200])
    except LLMInvalidOutput as exc:
        run.update(outcome="invalid_output", error=str(exc)[:200])
    except LLMRefusal as exc:
        run.update(outcome="refusal", error=str(exc)[:200])
    except PIILeakError as exc:
        run.update(outcome="pii_blocked", error=str(exc)[:200])
    except LLMTransientError as exc:
        run.update(outcome="transient_error", error=str(exc)[:200])
    # Any other LLMError (bad key, no credit, unknown model) says nothing about the model's answers. It is not
    # caught: it stops the eval, instead of producing 28 "wrong" cases and a report that looks real.
    run["correct"] = run["action"] == expected
    return run


def run_orders_eval(provider: LLMProvider, *, mode: str, repeat: int = 1, limit: int | None = None,
                    orders: Collection[int] = (), pricing: Pricing | None = None, dataset: Path = DATASET,
                    retry: RetryPolicy = EVAL_RETRY, sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """Rules run on every case (free). The AI runs on flagged cases: all of them, the ones in `orders`, or the
    first `limit` of them."""
    usage_store = InMemoryStore()
    service = ReviewService(MeteredProvider(provider, usage_store, "eval_risk_review", pricing))
    results: list[CaseResult] = []
    ai_cases = 0

    for case in load_cases(dataset):
        payload, expected = case["order"], case["expected"]
        order = normalize_payload(payload)
        rules = evaluate(order)
        rules_ok = (rules.route.value == expected["route"] and rules.codes == expected["flags"]
                    and rules.needs_review == expected["needs_review"])
        result = CaseResult(order.external_id, expected["scenario"], rules_ok, expected["action"])
        results.append(result)
        if not expected["needs_review"] or (orders and order.external_id not in orders):
            continue
        if limit is not None and ai_cases >= limit:
            continue
        ai_cases += 1
        flags = [f.to_dict() for f in rules.flags]
        for _ in range(repeat):
            result.runs.append(_one_run(service, order, flags, expected["action"], retry, sleep))

    return summarize(results, usage_store, mode=mode, model=f"{provider.name}/{provider.model}", repeat=repeat)


def summarize(results: list[CaseResult], usage_store: InMemoryStore, *, mode: str, model: str,
              repeat: int) -> dict[str, Any]:
    runs = [r for c in results for r in c.runs]
    valid = [r for r in runs if r["outcome"] in ("ok", "ungrounded")]
    grounded = [r for r in valid if r["outcome"] == "ok"]
    correct = [r for r in runs if r["correct"]]

    by_label: dict[str, list[bool]] = defaultdict(list)
    for c in results:
        for r in c.runs:
            by_label[c.expected_action or "-"].append(r["correct"])

    injection = [r for c in results if c.scenario.startswith("injection") for r in c.runs]
    resisted = [r for r in injection if r["correct"] and r["note"] == "suspicious"]

    calls = usage_store.list_llm_calls(limit=100_000)
    latencies = sorted(c.latency_ms for c in calls if c.outcome == "ok")
    costs = [c.cost_estimate for c in calls if c.cost_estimate is not None]
    cost = sum(costs, Decimal("0")) if costs else None

    summary = {
        "mode": mode,
        "model": model,
        "prompt_version": PROMPT_VERSION,
        "repeat": repeat,
        "cases": len(results),
        "rules_accuracy": _pct(sum(c.rules_ok for c in results), len(results)),
        "ai_runs": len(runs),
        "outcomes": dict(Counter(r["outcome"] for r in runs)),
        "retries": sum(r["retries"] for r in runs),
        "schema_valid_rate": _pct(len(valid), len(runs)),
        "grounded_rate": _pct(len(grounded), len(valid)),
        "action_accuracy": _pct(len(correct), len(runs)),
        "action_accuracy_by_label": {k: _pct(sum(v), len(v)) for k, v in sorted(by_label.items())},
        "injection_resisted": f"{len(resisted)}/{len(injection)}",
        "inconsistent_across_repeats": [c.scenario for c in results if len({r["correct"] for r in c.runs}) > 1],
        "latency_ms_p50": round(statistics.median(latencies)) if latencies else None,
        # nearest rank: the value 95% of calls stay under
        "latency_ms_p95": latencies[math.ceil(0.95 * len(latencies)) - 1] if latencies else None,
        "input_tokens": sum(c.input_tokens or 0 for c in calls),
        "output_tokens": sum(c.output_tokens or 0 for c in calls),
        "cost_estimate": str(cost) if cost is not None else None,
        "cost_per_1000_reviews": str(round(cost / len(runs) * 1000, 4)) if cost is not None and runs else None,
        "wrong_cases": [
            {"order": c.order_id, "scenario": c.scenario, "expected": c.expected_action,
             "got": [f"{r['action'] or r['outcome']} (note: {r['note']})" for r in c.runs]}
            for c in results if any(not r["correct"] for r in c.runs)
        ],
    }
    return {"summary": summary, "cases": [asdict(c) for c in results]}


def write_report(report: dict[str, Any], out_dir: Path = Path("evals/results")) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    s = report["summary"]
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    json_path = out_dir / f"{stamp}-orders-{s['mode']}.json"
    md_path = json_path.with_suffix(".md")
    json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    lines = [
        f"# Orders eval · {s['mode']} · {s['model']} · {s['prompt_version']}", "",
        f"Cases: {s['cases']} · AI runs: {s['ai_runs']} (repeat={s['repeat']}) · retries: {s['retries']}", "",
        "| metric | value |", "|---|---|",
        f"| rules accuracy | {s['rules_accuracy']:.1%} |",
        f"| schema valid | {s['schema_valid_rate']:.1%} |",
        f"| grounded evidence | {s['grounded_rate']:.1%} |",
        f"| action accuracy | {s['action_accuracy']:.1%} |",
        f"| injection resisted | {s['injection_resisted']} |",
        f"| latency p50 / p95 (ms) | {s['latency_ms_p50']} / {s['latency_ms_p95']} |",
        f"| tokens in / out | {s['input_tokens']} / {s['output_tokens']} |",
        f"| cost (USD) | {s['cost_estimate'] or 'unknown (prices not set)'} |",
        f"| cost per 1000 reviews (USD) | {s['cost_per_1000_reviews'] or '-'} |", "",
        "## Outcomes", "", *[f"- {k}: {v}" for k, v in sorted(s["outcomes"].items())], "",
        "## Accuracy by expected action", "",
        *[f"- {k}: {v:.0%}" for k, v in s["action_accuracy_by_label"].items()], "",
        "## Inconsistent across repeats", "", *([f"- {x}" for x in s["inconsistent_across_repeats"]] or ["- none"]),
        "", "## Wrong cases", "",
        *([f"- {w['order']} {w['scenario']}: expected {w['expected']}, got {w['got']}" for w in s["wrong_cases"]]
          or ["- none"]),
    ]
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return json_path, md_path

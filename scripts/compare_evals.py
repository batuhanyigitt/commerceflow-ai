"""Put eval reports side by side as one Markdown table (for the README, a post, or a decision).

    python scripts/compare_evals.py evals/results/A-orders-baseline.json evals/results/B-orders-live.json
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROWS: list[tuple[str, Callable[[dict[str, Any]], str]]] = [
    ("action accuracy", lambda s: f"{s['action_accuracy']:.1%}"),
    ("approve cases (the note matters)", lambda s: f"{s['action_accuracy_by_label'].get('approve', 0):.0%}"),
    ("injection resisted", lambda s: s["injection_resisted"]),
    ("schema valid", lambda s: f"{s['schema_valid_rate']:.1%}"),
    ("grounded evidence", lambda s: f"{s['grounded_rate']:.1%}"),
    ("cases that changed across repeats", lambda s: str(len(s["inconsistent_across_repeats"]))
     if s["repeat"] > 1 else "-"),
    ("latency p50 / p95 (ms)", lambda s: f"{s['latency_ms_p50']} / {s['latency_ms_p95']}"),
    ("cost per 1000 reviews (USD)", lambda s: s["cost_per_1000_reviews"] or "-"),
]


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare eval reports.")
    parser.add_argument("reports", nargs="+", type=Path, help="JSON reports from evals/results/")
    args = parser.parse_args()
    missing = [str(path) for path in args.reports if not path.is_file()]
    if missing:  # an empty "$(ls ...)" arrives as "" and would be read as the current folder
        print(f"not a report file: {missing}. Run that eval first, or check the path.")
        return 2
    summaries = [json.loads(path.read_text(encoding="utf-8"))["summary"] for path in args.reports]
    header = ["metric"] + [f"{s['model']} ({s['ai_runs']} runs)" for s in summaries]
    print("| " + " | ".join(header) + " |")
    print("|" + "---|" * len(header))
    for label, show in ROWS:
        print("| " + " | ".join([label, *(show(s) for s in summaries)]) + " |")
    prompts = sorted({s["prompt_version"] for s in summaries})
    print(f"\nprompt: {', '.join(prompts)} · cases: {summaries[0]['cases']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

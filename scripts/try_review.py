"""Try the AI risk review on fixture orders, without the database: a playground for the prompt.

    python scripts/try_review.py 1026 1022 1038
    LLM_PROVIDER=openai LLM_MODEL=gpt-6-luna python scripts/try_review.py 1038

Uses the provider configured in .env. Every flagged order is one real, billed call (a fraction of a cent
with a small model). Orders the rules did not flag are never sent to the model.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from commerceflow.config import Settings, load_dotenv
from commerceflow.domain.normalize import normalize_payload
from commerceflow.domain.rules import evaluate
from commerceflow.jobs.retry import PermanentError, TransientError
from commerceflow.llm.factory import build_provider
from commerceflow.review.service import ReviewService

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "orders"


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the AI risk review on fixture orders.")
    parser.add_argument("orders", type=int, nargs="+", help="fixture order ids, e.g. 1026 1038")
    args = parser.parse_args()
    load_dotenv()
    service = ReviewService(build_provider(Settings.from_env()))
    print(f"provider: {service.provider.name}/{service.provider.model}")

    for order_id in args.orders:
        payload = json.loads((FIXTURES / f"order_{order_id}.json").read_text(encoding="utf-8"))
        order = normalize_payload(payload)
        flags = [f.to_dict() for f in evaluate(order).flags]
        print(f"\n#{order_id}  flags={[f['code'] for f in flags]}  note={order.customer_note!r}")
        if not flags:
            print("   not flagged: the model is not called")
            continue
        try:
            review = service.review(order, flags)
        except (PermanentError, TransientError) as exc:
            print(f"   REJECTED  {type(exc).__name__}: {exc}")
            continue
        print(f"   -> {review.suggested_action}  (risk={review.risk_level}, note={review.customer_note_assessment})")
        for reason in review.reasons:
            print(f"      - {reason}")
        for item in review.evidence:
            print(f"      [{item.field}] {item.observation}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

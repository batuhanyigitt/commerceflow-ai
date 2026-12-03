import copy
import json
from decimal import Decimal
from pathlib import Path

import pytest

from commerceflow.domain.normalize import normalize_payload
from commerceflow.domain.rules import FlagCode, Route, RuleConfig, evaluate

LABELS = Path(__file__).resolve().parent.parent / "evals" / "datasets" / "orders_v1.jsonl"


def labeled_cases():
    rows = [json.loads(line) for line in LABELS.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [pytest.param(r["order"], r["expected"], id=r["expected"]["scenario"]) for r in rows]


@pytest.mark.parametrize(("payload", "expected"), labeled_cases())
def test_rules_match_hand_written_labels(payload, expected):
    result = evaluate(normalize_payload(payload))
    assert result.route.value == expected["route"]
    assert result.codes == expected["flags"]
    assert result.needs_review == expected["needs_review"]


def test_high_value_threshold_is_inclusive(order_payloads):
    order = normalize_payload(order_payloads[1001])  # 186.96 PLN
    cfg = RuleConfig(high_value_thresholds={"PLN": Decimal("186.96")})
    assert FlagCode.HIGH_VALUE in [f.code for f in evaluate(order, cfg).flags]
    cfg = RuleConfig(high_value_thresholds={"PLN": Decimal("186.97")})
    assert FlagCode.HIGH_VALUE not in [f.code for f in evaluate(order, cfg).flags]


def test_total_tolerance_allows_one_cent_rounding(order_payloads):
    payload = copy.deepcopy(order_payloads[1001])
    payload["total"] = str(Decimal(payload["total"]) + Decimal("0.01"))
    assert "TOTAL_MISMATCH" not in evaluate(normalize_payload(payload)).codes
    payload["total"] = str(Decimal(payload["total"]) + Decimal("0.01"))
    assert "TOTAL_MISMATCH" in evaluate(normalize_payload(payload)).codes


def test_flags_on_closed_orders_do_not_open_reviews(order_payloads):
    result = evaluate(normalize_payload(order_payloads[1012]))  # completed + high value
    assert result.route == Route.CLOSED
    assert result.codes == ["HIGH_VALUE"]
    assert result.needs_review is False


def test_every_flag_has_a_human_readable_detail(order_payloads):
    for payload in order_payloads.values():
        for flag in evaluate(normalize_payload(payload)).flags:
            assert flag.detail

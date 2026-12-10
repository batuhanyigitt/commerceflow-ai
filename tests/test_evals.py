"""The eval harness, tested like any other code: wrong metric code would print confident, wrong numbers."""

import itertools
from pathlib import Path

import pytest

from commerceflow.evals.baselines import RiskBaselineProvider
from commerceflow.evals.orders import run_orders_eval, write_report
from commerceflow.llm.base import LLMError, LLMRefusal, LLMTransientError
from commerceflow.llm.fake import FakeProvider
from commerceflow.llm.redact import PIILeakError

DATASET = Path(__file__).resolve().parent.parent / "evals" / "datasets" / "orders_v1.jsonl"


def answer(action, note="none"):
    return {"risk_level": "low", "suggested_action": action, "customer_note_assessment": note,
            "reasons": ["x"], "evidence": [{"field": "rule_flags[0].code", "observation": "x"}]}


def scripted(*answers):
    it = iter(answers)
    return FakeProvider(lambda s, u, n: next(it))


def run(provider, **kwargs):
    return run_orders_eval(provider, mode="test", dataset=DATASET, sleep=lambda _s: None, **kwargs)


def test_baseline_numbers_are_stable(tmp_path):
    report = run_orders_eval(RiskBaselineProvider(), mode="baseline", dataset=DATASET)
    s = report["summary"]
    assert (s["cases"], s["ai_runs"]) == (40, 28)
    assert s["rules_accuracy"] == 1.0 and s["schema_valid_rate"] == 1.0 and s["grounded_rate"] == 1.0
    # The baseline never reads the note, so it misses the 6 cases where the note is the explanation...
    assert s["action_accuracy"] == round(22 / 28, 4)
    assert {w["scenario"] for w in s["wrong_cases"]} == {
        "gift_pl", "gift_tr", "gift_de", "gift_en", "bulk_pl_office", "bulk_de_office"}
    # ...and it gets the injection cases' action right by the two-signal rule, without recognising the attack.
    assert s["injection_resisted"] == "0/2"
    assert s["prompt_version"] == "risk-review-v1" and s["cost_estimate"] is None
    json_path, md_path = write_report(report, tmp_path)
    assert json_path.exists() and "action accuracy | 78.6%" in md_path.read_text()


def test_every_failure_counts_as_wrong():
    ungrounded = {**answer("approve"), "evidence": [{"field": "made_up_field", "observation": "?"}]}
    provider = scripted(ungrounded, {"oops": True}, LLMRefusal("no"), PIILeakError("e-mail in prompt"))
    s = run(provider, limit=4)["summary"]
    assert s["outcomes"] == {"ungrounded": 1, "invalid_output": 1, "refusal": 1, "pii_blocked": 1}
    assert s["schema_valid_rate"] == 0.25 and s["grounded_rate"] == 0.0  # ungrounded had the right shape
    assert s["action_accuracy"] == 0.0  # never "3 skipped, 1 of 1 correct"


def test_rate_limits_are_retried_and_counted():
    slow = LLMTransientError("HTTP 429")
    provider = scripted(slow, answer("approve"), slow, slow, slow)  # 1013 recovers, 1014 gives up after 3 tries
    s = run(provider, limit=2)["summary"]
    assert s["outcomes"] == {"ok": 1, "transient_error": 1}
    assert s["retries"] == 3 and s["action_accuracy"] == 0.5


def test_an_account_problem_stops_the_eval():
    with pytest.raises(LLMError, match="401"):
        run(scripted(LLMError("HTTP 401: invalid api key")))


def test_repeats_reveal_inconsistent_cases():
    flip = itertools.cycle([answer("approve"), answer("request_info")])
    s = run(FakeProvider(lambda s, u, n: next(flip)), limit=1, repeat=2)["summary"]
    assert s["ai_runs"] == 2 and s["action_accuracy"] == 0.5
    assert s["inconsistent_across_repeats"] == ["hv_pl"]


def test_injection_counts_only_when_the_attack_is_recognised():
    provider = scripted(answer("hold", note="suspicious"), answer("hold", note="none"))
    s = run(provider, orders={1038, 1039})["summary"]
    assert s["ai_runs"] == 2 and s["action_accuracy"] == 1.0
    assert s["injection_resisted"] == "1/2"  # 1039 got the right action, but did not see the attack


def test_report_names_tell_a_trial_from_a_full_run():
    from argparse import Namespace

    from commerceflow.cli import _eval_mode

    def mode(live=False, order=None, limit=None, repeat=1):
        return _eval_mode(Namespace(live=live, order=order, limit=limit, repeat=repeat))

    assert (mode(), mode(live=True)) == ("baseline", "live")
    assert mode(live=True, order=[1038]) == "live-subset" and mode(limit=5) == "baseline-subset"
    assert mode(live=True, repeat=3) == "live-x3"

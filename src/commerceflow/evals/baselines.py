"""Baselines: the simplest thing that could work, written as a fake "provider".

An LLM is only worth its cost and its risks if it beats a trivial baseline on YOUR data. This one applies the
action rubric to the rule flags and never reads the customer note. The cases where the note matters (a gift
for someone abroad, a purchase for an office) are exactly where the LLM has to earn its place.

Because it is a provider, it goes through the same path as a real model: the same prompt, the same personal
data check, the same schema and evidence validation. So the eval can run in CI with no API key and still
catch a broken prompt builder or validator.
"""

from __future__ import annotations

import json
import re
from typing import Any

from commerceflow.evals.triage import TriageBaselineProvider
from commerceflow.llm.base import LLMError, LLMProvider, LLMResult

SYSTEM_FLAGS = {"TOTAL_MISMATCH", "UNKNOWN_STATUS", "UNSUPPORTED_CURRENCY"}
RISK_FLAGS = {"HIGH_VALUE", "COUNTRY_MISMATCH", "BULK_QUANTITY"}


def order_from_prompt(user: str) -> dict[str, Any]:
    """The JSON inside <order>...</order>: the baseline sees exactly what a model sees, nothing more."""
    match = re.search(r"<order>\s*(\{.*\})\s*</order>", user, flags=re.S)
    if not match:
        raise ValueError("no <order> block in the prompt")
    data: dict[str, Any] = json.loads(match.group(1))
    return data


class RiskBaselineProvider:
    """Flags-only rubric. Never reads the customer note."""

    name = "baseline"
    model = "flags-rubric-v1"

    def complete_json(self, *, system: str, user: str, schema: dict[str, Any], schema_name: str) -> LLMResult:
        view = order_from_prompt(user)
        codes = [f["code"] for f in view["rule_flags"]]
        risk = [c for c in codes if c in RISK_FLAGS]
        if any(c in SYSTEM_FLAGS for c in codes):
            action, level = "escalate", "high"
        elif len(risk) >= 2:
            action, level = "hold", "high"
        elif risk == ["HIGH_VALUE"]:
            action, level = "approve", "low"
        else:
            action, level = "request_info", "medium"
        evidence = [{"field": f"rule_flags[{i}].code", "observation": c} for i, c in enumerate(codes)][:6]
        data = {
            "risk_level": level,
            "suggested_action": action,
            "customer_note_assessment": "unrelated" if view.get("customer_note") else "none",
            "reasons": [f"Rubric applied to the flags: {', '.join(codes) or 'none'}"],
            "evidence": evidence or [{"field": "total", "observation": "no flags"}],
        }
        return LLMResult(data=data, provider=self.name, model=self.model, latency_ms=0, input_tokens=0,
                         output_tokens=0)



class BaselineProvider:
    name = "baseline"
    model = "rules-v1"

    def __init__(self) -> None:
        self.providers: dict[str, LLMProvider] = {
            "risk_review": RiskBaselineProvider(),
            "ticket_triage": TriageBaselineProvider(),
        }

    def complete_json(self, *, system: str, user: str, schema: dict[str, Any], schema_name: str) -> LLMResult:
        provider = self.providers.get(schema_name)
        if provider is None:
            raise LLMError("schema is not supported by the offline baseline")
        return provider.complete_json(system=system, user=user, schema=schema, schema_name=schema_name)

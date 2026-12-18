"""Summarize QA findings and reject references absent from the source report."""

from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from commerceflow.llm.base import LLMInvalidOutput, LLMProvider, provider_schema
from commerceflow.llm.fake import FakeProvider

FindingId = Annotated[str, StringConstraints(pattern=r"^(pl|de|tr):[a-z][a-z_]{0,60}$")]
Severity = Literal["low", "medium", "high"]


class QAReport(BaseModel):
    findings: list[FindingId] = Field(max_length=100)


class SummaryItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    test_id: FindingId
    severity: Severity
    title: str = Field(min_length=1, max_length=120)
    likely_cause: str = Field(min_length=1, max_length=300)
    suggested_next_step: str = Field(min_length=1, max_length=300)


class QASummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    overall: str = Field(min_length=1, max_length=300)
    items: list[SummaryItem] = Field(max_length=100)


class UngroundedSummary(LLMInvalidOutput):
    """The output cites a finding that is absent from the report."""


SYSTEM_PROMPT = """\
Summarize the supplied storefront QA findings in English.
Use exact test IDs from the input. Separate observed failures from suspected causes.
If the input has no findings, return an empty items list and say so in overall.
"""


def summarize(provider: LLMProvider, report: QAReport) -> QASummary:
    result = provider.complete_json(
        system=SYSTEM_PROMPT, user=report.model_dump_json(),
        schema=provider_schema(QASummary), schema_name="qa_summary",
    )
    try:
        summary = QASummary.model_validate(result.data)
    except ValidationError:
        raise LLMInvalidOutput("QA summary schema validation failed") from None

    known = set(report.findings)
    if any(item.test_id not in known for item in summary.items):
        raise UngroundedSummary("QA summary references an unknown finding")
    return summary


def _baseline(_system: str, user: str, _schema_name: str) -> dict[str, Any]:
    report = QAReport.model_validate_json(user)
    items = []
    for finding in report.findings:
        market, check = finding.split(":", 1)
        severity = "low"
        if check in {"checkout_completes", "price_currency"}:
            severity = "high"
        elif check in {"add_to_cart_label", "no_js_errors", "no_5xx"}:
            severity = "medium"
        items.append({
            "test_id": finding,
            "severity": severity,
            "title": f"{market.upper()} · {check}",
            "likely_cause": "The report alone does not establish the root cause.",
            "suggested_next_step": "Review the screenshot and Playwright trace for this market.",
        })
    overall = f"Findings reported: {len(items)}." if items else "No findings."
    return {"overall": overall, "items": items}


def summarize_file(path: Path, *, provider: LLMProvider | None = None) -> QASummary:
    report = QAReport.model_validate_json(path.read_bytes())
    if provider is None or not report.findings:
        provider = FakeProvider(_baseline, model="qa-baseline")
    return summarize(provider, report)

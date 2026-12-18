import pytest

from commerceflow.cli import main
from commerceflow.llm.base import LLMTransientError
from commerceflow.llm.fake import FakeProvider
from commerceflow.qa.summarize import QAReport, UngroundedSummary, summarize, summarize_file


def test_baseline_keeps_exact_finding_id(tmp_path):
    report = tmp_path / "report.json"
    report.write_text('{"findings": ["de:price_currency"]}', encoding="utf-8")
    summary = summarize_file(report)
    assert [item.test_id for item in summary.items] == ["de:price_currency"]
    assert summary.items[0].severity == "high"
    assert summary.overall == "Findings reported: 1."


def test_baseline_has_no_items_when_report_has_no_findings(tmp_path):
    report = tmp_path / "report.json"
    report.write_text('{"findings": []}', encoding="utf-8")
    assert summarize_file(report).items == []
    assert summarize_file(report).overall == "No findings."


def test_summary_rejects_a_finding_absent_from_report():
    provider = FakeProvider(lambda *_: {
        "overall": "Checkout sorunları var.",
        "items": [{
            "test_id": "tr:checkout_completes",
            "severity": "high",
            "title": "Checkout tamamlanmadı",
            "likely_cause": "Bir JavaScript sorunu olabilir.",
            "suggested_next_step": "Trace kaydını incele.",
        }],
    })
    with pytest.raises(UngroundedSummary):
        summarize(provider, QAReport(findings=["de:price_currency"]))



def test_live_summary_cli_stops_on_rate_limit_without_retry(tmp_path, monkeypatch, capsys):
    report = tmp_path / "report.json"
    report.write_text('{"findings": ["de:price_currency"]}', encoding="utf-8")
    provider = FakeProvider(lambda *_: LLMTransientError("HTTP 429: private provider detail"))
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setattr("commerceflow.llm.factory.build_provider", lambda _settings: provider)

    assert main(["qa", "summarize", str(report), "--live"]) == 2
    assert len(provider.calls) == 1
    output = capsys.readouterr().out
    assert "HTTP 429" in output
    assert "private provider detail" not in output

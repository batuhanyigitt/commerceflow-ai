"""Verify exit codes and artifacts through the public eval CLI."""

import json
from pathlib import Path
from shutil import copyfile

import pytest

from commerceflow.cli import main
from commerceflow.evals.orders import DATASET


@pytest.mark.parametrize(("minimum", "exit_code"), [("0.75", 0), ("1.0", 1)])
def test_orders_cli_reports_results_and_enforces_action_gate(tmp_path, monkeypatch, capsys, minimum, exit_code):
    dataset = Path(__file__).resolve().parents[1] / DATASET
    (tmp_path / DATASET).parent.mkdir(parents=True)
    copyfile(dataset, tmp_path / DATASET)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("commerceflow.cli.load_dotenv", lambda: None)

    assert main(["eval", "orders", "--min-action-accuracy", minimum]) == exit_code

    [report] = (tmp_path / "evals/results").glob("*-orders-baseline.json")
    summary = json.loads(report.read_text(encoding="utf-8"))["summary"]
    assert summary["ai_runs"] == 28
    assert report.with_suffix(".md").is_file()
    assert ("EVAL GATE FAILED" in capsys.readouterr().out) == bool(exit_code)

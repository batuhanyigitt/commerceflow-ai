"""`make setup`: fills empty local secrets, never touches a value someone set, never weakens file permissions."""

import importlib.util
import secrets
import stat
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("init_env", ROOT / "scripts" / "init_env.py")
init_env = importlib.util.module_from_spec(spec)
spec.loader.exec_module(init_env)


def test_empty_secrets_are_filled_and_set_values_are_kept():
    lines, filled = init_env.complete([
        "# WOO_WEBHOOK_SECRET= in a comment is not a setting",
        "WOO_WEBHOOK_SECRET=mine",
        "DASHBOARD_API_KEY=",
        "DASHBOARD_OPERATOR_USER=",
        "LLM_PROVIDER=openai",
    ])
    values = dict(line.split("=", 1) for line in lines if "=" in line and not line.startswith("#"))
    assert values["WOO_WEBHOOK_SECRET"] == "mine" and values["LLM_PROVIDER"] == "openai"
    assert len(values["DASHBOARD_API_KEY"]) >= 30 and values["DASHBOARD_OPERATOR_USER"] == "operator"
    assert len(values["TICKETS_API_KEY"]) >= 30 and len(values["DASHBOARD_OPERATOR_PASSWORD"]) >= 30
    assert sorted(filled) == ["DASHBOARD_API_KEY", "DASHBOARD_OPERATOR_PASSWORD", "DASHBOARD_OPERATOR_USER",
                              "TICKETS_API_KEY"]
    assert lines[0].startswith("# WOO_WEBHOOK_SECRET=")


def test_secrets_differ_and_a_second_run_changes_nothing():
    lines, _ = init_env.complete(["DASHBOARD_API_KEY=", "TICKETS_API_KEY="])
    values = dict(line.split("=", 1) for line in lines if "=" in line and not line.startswith("#"))
    assert values["DASHBOARD_API_KEY"] != values["TICKETS_API_KEY"]
    assert init_env.complete(lines) == (lines, [])


def test_a_new_env_file_is_private(tmp_path, monkeypatch):
    (tmp_path / ".env.example").write_text("APP_ENV=dev\nDASHBOARD_API_KEY=\n", encoding="utf-8")
    monkeypatch.setattr(init_env, "ENV", tmp_path / ".env")
    monkeypatch.setattr(init_env, "EXAMPLE", tmp_path / ".env.example")
    assert init_env.main() == 0
    assert stat.S_IMODE((tmp_path / ".env").stat().st_mode) == 0o600
    assert "APP_ENV=dev" in (tmp_path / ".env").read_text(encoding="utf-8")
    assert not (tmp_path / ".env.tmp").exists()


def test_fresh_database_credentials_match_local_connection_url():
    defaults = init_env.local_database_defaults([])
    assert urlsplit(defaults["DATABASE_URL"]).password == defaults["COMMERCEFLOW_DB_PASSWORD"]
    assert len({defaults[key] for key in ("COMMERCEFLOW_DB_PASSWORD", "WOO_DB_PASSWORD", "WOO_DB_ROOT_PASSWORD")}) == 3


def test_existing_local_database_password_is_preserved():
    password = secrets.token_urlsafe(24) + "@"
    encoded = quote(password, safe="")
    dsn = urlunsplit(("postgresql", f"commerceflow:{encoded}@localhost", "/commerceflow", "", ""))
    lines = [f"DATABASE_URL={dsn}"]
    defaults = init_env.local_database_defaults(lines)
    completed, _ = init_env.complete(lines, defaults)
    assert completed[0] == lines[0]
    assert f"COMMERCEFLOW_DB_PASSWORD={password}" in completed

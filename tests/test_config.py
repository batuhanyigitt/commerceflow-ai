import os

import pytest

from commerceflow.config import Settings, load_dotenv


def test_from_env_reads_known_keys_only():
    s = Settings.from_env({"DATABASE_URL": "postgresql://x", "APP_ENV": "test", "UNRELATED": "1"})
    assert s.database_url == "postgresql://x"
    assert s.app_env == "test"


def test_require_fails_fast_on_missing_values():
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        Settings.from_env({}).require("database_url")


def test_load_dotenv_does_not_override_existing(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("# comment\nCF_TEST_A=from_file\nCF_TEST_B='quoted'\n", encoding="utf-8")
    monkeypatch.setenv("CF_TEST_A", "from_shell")
    monkeypatch.delenv("CF_TEST_B", raising=False)
    load_dotenv(env_file)
    assert os.environ["CF_TEST_A"] == "from_shell"
    assert os.environ["CF_TEST_B"] == "quoted"


def test_empty_values_mean_not_set():
    s = Settings.from_env({"LLM_TEMPERATURE": "", "LLM_PROVIDER": "", "LLM_MAX_TOKENS": "512"})
    assert s.llm_temperature is None    # not 0.0, and no validation error for ""
    assert s.llm_provider == "fake"     # the default
    assert s.llm_max_tokens == 512

"""Application settings, read from environment variables (and an optional .env file).

We keep this dependency-free on purpose: a tiny .env reader + a pydantic model.
Missing required settings fail fast at startup instead of failing later inside a request.
"""

from __future__ import annotations

import os
from decimal import Decimal
from pathlib import Path

from pydantic import BaseModel, Field


def load_dotenv(path: str | Path = ".env") -> None:
    """Load KEY=VALUE lines into os.environ without overriding existing variables."""
    p = Path(path)
    if not p.exists():
        return
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key.strip(), value)


class Settings(BaseModel):
    app_env: str = "dev"
    database_url: str = Field(default="", description="postgresql://user:pass@host:port/db")

    # WooCommerce (read-only credentials for the app)
    woo_base_url: str = ""
    woo_auth_user: str = ""
    woo_auth_password: str = ""
    woo_timeout_s: float = 10.0
    woo_webhook_secret: str = ""
    # The one write: decisions become private order notes, through the commerceflow-review-notes mu-plugin.
    # A separate user with only the "CommerceFlow note writer" role. Empty = decisions stay in CommerceFlow.
    woo_notes_user: str = ""
    woo_notes_password: str = ""
    tickets_api_key: str = ""
    dashboard_api_key: str = ""
    eval_results_dir: str = "evals/results"   # the dashboard's eval page reads the newest reports here

    # LLM
    llm_provider: str = "fake"            # fake | baseline | openai | anthropic | ollama
    llm_model: str = ""
    openai_api_key: str = ""
    anthropic_api_key: str = ""
    ollama_base_url: str = "http://localhost:11434"
    llm_timeout_s: float = 30.0
    llm_temperature: float | None = None  # leave empty unless your model accepts it
    llm_max_tokens: int = 1024
    llm_price_in_per_mtok: Decimal | None = None   # from the provider's pricing page
    llm_price_out_per_mtok: Decimal | None = None

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Settings:
        source = dict(os.environ) if env is None else env
        # empty strings mean "not set" (so optional numbers like LLM_TEMPERATURE= stay None)
        data = {name: source[name.upper()] for name in cls.model_fields
                if name.upper() in source and source[name.upper()] != ""}
        return cls.model_validate(data)

    @property
    def woo_notes_enabled(self) -> bool:
        return bool(self.woo_base_url and self.woo_notes_user and self.woo_notes_password)

    def require(self, *names: str) -> None:
        """Fail fast when a feature needs settings that are empty."""
        missing = [n.upper() for n in names if not getattr(self, n)]
        if missing:
            raise RuntimeError(f"missing required settings: {', '.join(missing)}")

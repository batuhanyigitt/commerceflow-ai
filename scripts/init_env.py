"""Create .env from .env.example, or complete an existing one, with random values for the local secrets.

    python3 scripts/init_env.py

Only empty or missing secrets are filled; a value you set yourself is never changed. Nothing secret is printed:
the dashboard password is in .env as DASHBOARD_OPERATOR_PASSWORD. Standard library only, so it runs on a clean
machine before anything is installed.
"""

from __future__ import annotations

import os
import secrets
import sys
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

ROOT = Path(__file__).resolve().parent.parent
ENV, EXAMPLE = ROOT / ".env", ROOT / ".env.example"
SECRETS = ("WOO_WEBHOOK_SECRET", "TICKETS_API_KEY", "DASHBOARD_API_KEY", "DASHBOARD_OPERATOR_PASSWORD")
DEFAULTS = {"DASHBOARD_OPERATOR_USER": "operator"}


def local_database_defaults(lines: list[str]) -> dict[str, str]:
    values = {}
    for line in lines:
        key, sep, value = line.partition("=")
        if sep:
            values[key.strip()] = value.strip().strip("'\"")
    dsn = urlsplit(values.get("DATABASE_URL", ""))
    password = values.get("COMMERCEFLOW_DB_PASSWORD")
    if not password and dsn.hostname in {"localhost", "127.0.0.1"} and dsn.username == "commerceflow":
        password = unquote(dsn.password or "")
    password = password or secrets.token_urlsafe(24)
    return {
        "COMMERCEFLOW_DB_PASSWORD": password,
        "DATABASE_URL": f"postgresql://commerceflow:{quote(password, safe='')}@localhost:5432/commerceflow",
        "WOO_DB_PASSWORD": secrets.token_urlsafe(24),
        "WOO_DB_ROOT_PASSWORD": secrets.token_urlsafe(24),
    }


def complete(lines: list[str], database_defaults: dict[str, str] | None = None) -> tuple[list[str], list[str]]:
    """Fill empty secrets and defaults in place; append the missing ones. Returns (lines, names filled)."""
    wanted = {**{name: None for name in SECRETS}, **DEFAULTS, **(database_defaults or {})}
    filled, seen, out = [], set(), []
    for line in lines:
        name, sep, value = line.partition("=")
        name = name.strip()
        if sep and not line.lstrip().startswith("#") and name in wanted:
            seen.add(name)
            if not value.strip():
                value = wanted[name] or secrets.token_urlsafe(24)
                line = f"{name}={value}"
                filled.append(name)
        out.append(line)
    missing = [name for name in wanted if name not in seen]
    if missing:
        out += ["", "# added by scripts/init_env.py"]
        for name in missing:
            out.append(f"{name}={wanted[name] or secrets.token_urlsafe(24)}")
            filled.append(name)
    return out, filled


def main() -> int:
    created = not ENV.exists()
    if created and not EXAMPLE.exists():
        print(".env.example not found: run this from a checkout of the repository", file=sys.stderr)
        return 1
    source = (EXAMPLE if created else ENV).read_text(encoding="utf-8").splitlines()
    lines, filled = complete(source, local_database_defaults(source))
    if not filled and not created:
        print(".env is complete: nothing changed")
        return 0
    # 0600: readable by you only. Written to a temporary file first, so a crash never leaves half a .env.
    tmp = ENV.with_name(".env.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    os.replace(tmp, ENV)
    print(f"{'created' if created else 'updated'} .env; filled: {', '.join(filled) or 'nothing'}")
    if "DASHBOARD_OPERATOR_PASSWORD" in filled:
        print("dashboard sign-in: DASHBOARD_OPERATOR_USER / DASHBOARD_OPERATOR_PASSWORD in .env")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""A deliberately small migration runner: numbered .sql files, applied once, in order.

Why not Alembic? With plain SQL you see exactly what PostgreSQL runs (constraints, indexes,
triggers, SKIP LOCKED). Alembic is a fine choice later; the idea is the same.

    migrations/0001_init.sql
    migrations/0002_rules_reviews.sql
    ...

Applied versions are recorded in `schema_migrations`. Each file runs in its own transaction,
so a broken migration leaves the database unchanged.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

FILENAME = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")


@dataclass(frozen=True)
class Migration:
    version: str
    path: Path

    @property
    def sql(self) -> str:
        return self.path.read_text(encoding="utf-8")


def migrations_dir() -> Path:
    return Path(os.environ.get("MIGRATIONS_DIR", "migrations"))


def discover(directory: Path) -> list[Migration]:
    """Return migrations sorted by version; reject badly named files and duplicate numbers."""
    found: dict[str, Migration] = {}
    for path in sorted(directory.glob("*.sql")):
        m = FILENAME.match(path.name)
        if not m:
            raise ValueError(f"bad migration filename: {path.name} (expected 0001_name.sql)")
        version = m.group(1)
        if version in found:
            raise ValueError(f"duplicate migration number {version}")
        found[version] = Migration(version, path)
    return [found[v] for v in sorted(found)]


def pending(all_migrations: list[Migration], applied: set[str]) -> list[Migration]:
    return [m for m in all_migrations if m.version not in applied]


def apply(database_url: str, directory: Path | None = None) -> list[str]:
    """Apply pending migrations. Returns the versions that were applied."""
    import psycopg  # imported here so the pure helpers above work without a DB driver

    directory = directory or migrations_dir()
    todo: list[str] = []
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            " version TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())"
        )
        applied = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
        for migration in pending(discover(directory), applied):
            with conn.transaction():
                conn.execute(migration.sql)  # no parameters -> multiple statements are allowed
                conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (migration.version,))
            todo.append(migration.version)
    return todo

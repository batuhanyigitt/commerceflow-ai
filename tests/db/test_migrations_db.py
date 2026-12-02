"""Runs against a real PostgreSQL. Skipped unless DATABASE_URL is set and psycopg is installed."""

import os

import pytest

psycopg = pytest.importorskip("psycopg")
pytestmark = pytest.mark.db

DATABASE_URL = os.environ.get("DATABASE_URL", "")
if not DATABASE_URL:
    pytest.skip("DATABASE_URL not set", allow_module_level=True)


def test_migrations_apply_and_are_idempotent():
    from commerceflow.db.migrate import apply

    apply(DATABASE_URL)
    assert apply(DATABASE_URL) == []  # second run applies nothing
    with psycopg.connect(DATABASE_URL) as conn:
        tables = {r[0] for r in conn.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'")}
    assert {"orders", "events", "schema_migrations"} <= tables

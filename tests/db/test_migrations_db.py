"""Runs against a real PostgreSQL. Skipped unless TEST_DATABASE_URL is set and psycopg is installed."""

import os

import pytest

psycopg = pytest.importorskip("psycopg")
pytestmark = pytest.mark.db

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "")
if not TEST_DATABASE_URL:
    pytest.skip("TEST_DATABASE_URL not set", allow_module_level=True)


def test_migrations_apply_and_are_idempotent():
    from commerceflow.db.migrate import apply

    apply(TEST_DATABASE_URL)
    assert apply(TEST_DATABASE_URL) == []  # second run applies nothing
    with psycopg.connect(TEST_DATABASE_URL) as conn:
        tables = {r[0] for r in conn.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'")}
    assert {"orders", "events", "schema_migrations"} <= tables

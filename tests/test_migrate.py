from pathlib import Path

import pytest

from commerceflow.db.migrate import discover, pending

REPO_MIGRATIONS = Path(__file__).resolve().parent.parent / "migrations"


def test_repo_migrations_are_well_formed():
    migrations = discover(REPO_MIGRATIONS)
    versions = [m.version for m in migrations]
    assert versions == sorted(versions)
    assert versions[0] == "0001"


def test_pending_skips_applied(tmp_path):
    for name in ["0001_a.sql", "0002_b.sql", "0003_c.sql"]:
        (tmp_path / name).write_text("SELECT 1;")
    todo = pending(discover(tmp_path), applied={"0001"})
    assert [m.version for m in todo] == ["0002", "0003"]


def test_rejects_bad_names_and_duplicates(tmp_path):
    (tmp_path / "1_bad.sql").write_text("SELECT 1;")
    with pytest.raises(ValueError, match="bad migration filename"):
        discover(tmp_path)
    (tmp_path / "1_bad.sql").unlink()
    (tmp_path / "0001_a.sql").write_text("SELECT 1;")
    (tmp_path / "0001_b.sql").write_text("SELECT 1;")
    with pytest.raises(ValueError, match="duplicate"):
        discover(tmp_path)

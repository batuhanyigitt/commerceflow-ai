"""PostgresStore validation must work even when the database is unavailable."""

import pytest
from psycopg_pool import PoolClosed

from commerceflow.store.postgres import PostgresStore


@pytest.fixture
def offline_store():
    store = PostgresStore("", min_size=0, max_size=1)
    store.close()
    return store


@pytest.mark.parametrize("status", ["pending", "approve", "reject", "", "APPROVED"])
def test_invalid_final_status_is_rejected_before_database_access(offline_store, status):
    with pytest.raises(ValueError, match="review status"):
        offline_store.decide_review(1, status, "anna", "Checked manually.")


@pytest.mark.parametrize("status", ["approved", "rejected"])
def test_valid_decision_propagates_database_unavailability(offline_store, status):
    with pytest.raises(PoolClosed):
        offline_store.decide_review(1, status, "anna", "Checked manually.")

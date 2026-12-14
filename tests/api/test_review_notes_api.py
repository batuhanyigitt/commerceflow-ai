"""The dashboard's decision queues the WooCommerce note when notes are on, and the review shows where it is."""

import json

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from commerceflow.api.app import create_app  # noqa: E402
from commerceflow.config import Settings  # noqa: E402
from commerceflow.pipeline import ingest_woocommerce_webhook, process_order  # noqa: E402
from commerceflow.review.woo_note import NOTE_JOB, note_dedupe_key  # noqa: E402
from commerceflow.security.webhook import sign  # noqa: E402
from commerceflow.store.memory import InMemoryStore  # noqa: E402

SECRET, KEY = "w", "dashboard-test-key"
AUTH = {"Authorization": f"Bearer {KEY}"}
NOTES = {"woo_base_url": "http://shop.test", "woo_notes_user": "commerceflow-notes", "woo_notes_password": "p"}


@pytest.fixture
def store(order_payloads):
    s = InMemoryStore()
    body = json.dumps(order_payloads[1026]).encode()
    ingest_woocommerce_webhook(s, SECRET, body, {"X-WC-Webhook-Topic": "order.updated",
                                                 "X-WC-Webhook-Signature": sign(body, SECRET)})
    process_order(s, 1026)
    assert [r.order_external_id for r in s.list_reviews("pending")] == [1026]
    return s


def client_for(store, **settings):
    return TestClient(create_app(Settings(woo_webhook_secret=SECRET, dashboard_api_key=KEY, **settings), store=store))


def reject(client, review_id=1):
    return client.post(f"/api/reviews/{review_id}/decision", headers={**AUTH, "X-Reviewer": "anna"},
                       json={"decision": "reject", "reason": "Address mismatch confirmed."})


def note_state(client, review_id=1):
    return client.get(f"/api/reviews/{review_id}", headers=AUTH).json()["woo_note"]


def test_with_notes_on_a_decision_queues_the_note_and_the_review_shows_it_pending(store):
    with client_for(store, **NOTES) as client:
        assert note_state(client) == {"state": "not_decided"}
        assert reject(client).status_code == 200
        job = store.get_job_by_dedupe_key(note_dedupe_key(1))
        assert job is not None and job.kind == NOTE_JOB
        assert note_state(client) == {"state": "pending", "attempts": 0, "last_error": None}

        store.record_review_note(1, 905, True)
        state = note_state(client)
        assert (state["state"], state["note_id"]) == ("written", 905) and state["written_at"]


def test_with_notes_off_nothing_is_queued_and_the_review_says_so(store):
    with client_for(store) as client:
        assert reject(client).status_code == 200
        assert store.get_job_by_dedupe_key(note_dedupe_key(1)) is None
        assert note_state(client) == {"state": "off"}


def test_a_failed_note_shows_why(store):
    with client_for(store, **NOTES) as client:
        reject(client)
        job = store.get_job_by_dedupe_key(note_dedupe_key(1))
        assert job is not None
        store.claim_job("w", job.run_after)
        error = "permanent: WooCommerce API 403: the notes user needs the role (rest_forbidden)"
        store.kill_job(job.id, error, 5)
        assert note_state(client) == {"state": "failed", "error": error}


def test_a_second_decision_is_still_a_conflict_and_queues_nothing_more(store):
    with client_for(store, **NOTES) as client:
        assert reject(client).status_code == 200
        assert reject(client).status_code == 409
        assert [j.kind for j in store.list_jobs() if j.kind == NOTE_JOB] == [NOTE_JOB]

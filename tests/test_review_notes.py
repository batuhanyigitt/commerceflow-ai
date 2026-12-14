"""Decisions become private WooCommerce order notes: once, even when the store is down or a response is lost."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from commerceflow.config import Settings
from commerceflow.http import HttpResponse, TransportError, TransportTimeout
from commerceflow.integrations.woo_client import WooApiError
from commerceflow.integrations.woo_notes import WooReviewNotes
from commerceflow.jobs.retry import TransientError
from commerceflow.jobs.worker import Worker, run_until_idle
from commerceflow.pipeline import build_handlers, ingest_order_payload
from commerceflow.review.decisions import decide, queue_missing_notes
from commerceflow.review.woo_note import MAX_NOTE_BYTES, NOTE_JOB, build_note, note_dedupe_key, note_marker
from commerceflow.store.base import ReviewRecord
from commerceflow.store.memory import InMemoryStore
from commerceflow.testing import RecordedRequest, ScriptedTransport, json_response

SHOP = "http://shop.test"
ROUTE = SHOP + "/wp-json/commerceflow/v1/orders/{}/review-notes"


class FakeShop:
    """Behaves like woo/mu-plugins/commerceflow-review-notes.php: one note per marker per order."""

    def __init__(self) -> None:
        self.notes: dict[int, list[tuple[int, str]]] = {}
        self.next_id = 700
        self.outages: list[HttpResponse | Exception] = []  # served before the shop answers normally
        self.lose_next_response = False                    # add the note, then time out

    def __call__(self, req: RecordedRequest) -> HttpResponse:
        if self.outages:
            item = self.outages.pop(0)
            if isinstance(item, Exception):
                raise item
            return item
        order_id = int(req.url.split("/orders/")[1].split("/")[0])
        marker, note = req.json["marker"], req.json["note"]
        hold = {"hold_acknowledged": True, "order_status": "on-hold"} if req.json.get("hold_order") else {}
        for note_id, text in self.notes.get(order_id, []):
            if text.startswith(marker):
                return json_response({"note_id": note_id, "created": False, **hold})
        self.next_id += 1
        self.notes.setdefault(order_id, []).append((self.next_id, note))
        if self.lose_next_response:
            self.lose_next_response = False
            raise TransportTimeout("read timed out")
        return json_response({"note_id": self.next_id, "created": True, **hold}, status=201)


class Clock:
    def __init__(self) -> None:
        self.now = datetime.now(UTC) + timedelta(seconds=1)  # jobs queued just now are due

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def store() -> InMemoryStore:
    s = InMemoryStore()
    review_id, _ = s.open_review(1026, [{"code": "HIGH_VALUE"}, {"code": "COUNTRY_MISMATCH"}])
    s.set_review_ai(review_id, "done", {"suggested_action": "hold", "risk_level": "high", "reasons": ["x"]})
    return s


def notes_client(shop: FakeShop) -> tuple[WooReviewNotes, ScriptedTransport]:
    transport = ScriptedTransport(handler=shop)
    return WooReviewNotes(SHOP + "/", "commerceflow-notes", "app pass", transport), transport


def run(store: InMemoryStore, shop: FakeShop, clock: Clock | None = None):  # type: ignore[no-untyped-def]
    client, transport = notes_client(shop)
    worker = Worker(store, build_handlers(store, notes=client), clock=clock or Clock())
    return run_until_idle(worker), transport


def decided_review(**changes: object) -> ReviewRecord:
    review = ReviewRecord(id=12, order_external_id=1026, status="rejected", flags=[{"code": "HIGH_VALUE"}],
                          ai_result={"suggested_action": "hold"}, decided_by="anna",
                          decision_reason="Address mismatch confirmed with the customer.",
                          decided_at=datetime(2026, 12, 14, 16, 31, tzinfo=UTC))
    for key, value in changes.items():
        setattr(review, key, value)
    return review


# --- the note ------------------------------------------------------------------------------------

def test_the_note_starts_with_its_marker_and_says_what_was_decided() -> None:
    note = build_note(decided_review(ai_result={"suggested_action": "hold", "risk_level": "high"}))
    assert note.startswith("[CommerceFlow review #12] Rejected by anna on 2026-12-14 16:31 UTC.")
    assert "Reason: Address mismatch confirmed with the customer." in note
    assert "Rule flags: HIGH_VALUE." in note and "AI suggestion: hold." in note
    assert "\nAI suggestion: hold.\nAI risk level: high.\nReason:" in note
    assert "Recorded by CommerceFlow." in note


def test_the_note_time_is_utc_whatever_the_database_session_timezone() -> None:
    berlin = datetime(2026, 12, 14, 18, 31, tzinfo=ZoneInfo("Europe/Berlin"))
    assert "on 2026-12-14 17:31 UTC" in build_note(decided_review(decided_at=berlin))
    naive = datetime(2026, 12, 14, 17, 31)  # treated as UTC
    assert "on 2026-12-14 17:31 UTC" in build_note(decided_review(decided_at=naive))


def test_the_longest_note_fits_the_plugin_limit_even_with_turkish_letters() -> None:
    longest = decided_review(decision_reason="ş" * 1000, decided_by="ğ" * 120,
                             flags=[{"code": f"FLAG_{i}"} for i in range(20)])
    assert len(build_note(longest).encode()) <= MAX_NOTE_BYTES


def test_an_undecided_review_has_no_note() -> None:
    with pytest.raises(ValueError):
        build_note(decided_review(status="pending", decided_at=None))


# --- the client ----------------------------------------------------------------------------------

def test_the_client_posts_marker_and_note_with_the_notes_user_and_nothing_else() -> None:
    client, transport = notes_client(FakeShop())
    result = client.add_review_note(1026, note_marker(12), note_marker(12) + " Approved.")
    assert (result.note_id, result.created) == (701, True)
    request = transport.requests[0]
    assert (request.method, request.url) == ("POST", ROUTE.format(1026))
    assert request.auth == ("commerceflow-notes", "app pass")
    assert set(request.json) == {"marker", "note"}  # no customer_note: the endpoint only writes private notes


def test_a_second_call_with_the_same_marker_finds_the_first_note() -> None:
    client, _ = notes_client(FakeShop())
    first = client.add_review_note(1026, note_marker(12), note_marker(12) + " Approved.")
    again = client.add_review_note(1026, note_marker(12), note_marker(12) + " Approved.")
    assert (again.note_id, again.created) == (first.note_id, False)


@pytest.mark.parametrize("failure", [json_response({}, status=503, headers={"Retry-After": "7"}),
                                     json_response({}, status=429), TransportError("connection refused")])
def test_an_unreachable_or_busy_store_is_a_transient_error(failure: HttpResponse | Exception) -> None:
    shop = FakeShop()
    shop.outages.append(failure)
    client, _ = notes_client(shop)
    with pytest.raises(TransientError) as exc:
        client.add_review_note(1026, note_marker(12), note_marker(12) + " x")
    if isinstance(failure, HttpResponse) and failure.status == 503:
        assert exc.value.retry_after == 7


@pytest.mark.parametrize(("status", "code", "hint"), [
    (404, "rest_no_route", "mu-plugin is not active"),
    (403, "rest_forbidden", "'CommerceFlow note writer' role"),
    (401, "incorrect_password", "application password is wrong"),
    (404, "commerceflow_order_not_found", "order does not exist"),
])
def test_setup_mistakes_are_permanent_errors_that_say_what_to_fix(status: int, code: str, hint: str) -> None:
    shop = FakeShop()
    shop.outages.append(json_response({"code": code, "message": "..."}, status=status))
    client, _ = notes_client(shop)
    with pytest.raises(WooApiError) as exc:
        client.add_review_note(1026, note_marker(12), note_marker(12) + " x")
    assert exc.value.status == status and hint in str(exc.value)


# --- decision -> job -> note ---------------------------------------------------------------------

def test_a_decision_queues_one_note_job_only_when_notes_are_on(store: InMemoryStore) -> None:
    decide(store, 1, "reject", "anna", "Address mismatch.", write_to_woo=True)
    job = store.get_job_by_dedupe_key(note_dedupe_key(1))
    assert job is not None and job.kind == NOTE_JOB and job.payload == {"review_id": 1, "hold_order": True}

    other = InMemoryStore()
    review_id, _ = other.open_review(1001, [{"code": "HIGH_VALUE"}])
    decide(other, review_id, "approve", "anna", "Looks fine.")
    assert other.get_job_by_dedupe_key(note_dedupe_key(review_id)) is None


def test_the_worker_writes_the_note_and_audits_it_once(store: InMemoryStore) -> None:
    decide(store, 1, "reject", "anna", "Address mismatch.", write_to_woo=True)
    shop = FakeShop()
    outcomes, _ = run(store, shop)

    assert [o.outcome for o in outcomes] == ["succeeded"]
    [(note_id, text)] = shop.notes[1026]
    assert text.startswith("[CommerceFlow review #1] Rejected by anna")
    review = store.get_review(1)
    assert review is not None and review.woo_note_id == note_id and review.woo_note_at is not None
    assert [a["action"] for a in store.audit] == ["review.rejected", "review.woo_note"]
    assert store.audit[1]["details"] == {"order_id": 1026, "note_id": note_id, "created": True}


def test_a_store_outage_is_retried_and_still_gives_one_note(store: InMemoryStore) -> None:
    decide(store, 1, "approve", "anna", "Customer confirmed.", write_to_woo=True)
    shop, clock = FakeShop(), Clock()
    shop.outages += [json_response({}, status=503), TransportError("connection refused")]
    client, _ = notes_client(shop)
    worker = Worker(store, build_handlers(store, notes=client), clock=clock)

    outcomes = []
    for _ in range(3):
        outcomes += run_until_idle(worker)
        clock.now += timedelta(hours=1)  # past any backoff
    assert [o.outcome for o in outcomes] == ["retry", "retry", "succeeded"]
    assert len(shop.notes[1026]) == 1


def test_rejected_order_syncs_hold_without_reopening_review(store, order_payloads):
    payload = {**order_payloads[1026], "status": "processing"}
    ingest_order_payload(store, "order.created", payload)
    decide(store, 1, "reject", "anna", "Address mismatch.", write_to_woo=True)
    _, transport = run(store, FakeShop())
    assert transport.requests[0].json["hold_order"] is True
    assert store.get_order(1026).status == "on-hold"
    confirmation = {**payload, "status": "on-hold",
                    "meta_data": [{"key": "commerceflow_hold_review_id", "value": "1"}]}
    assert ingest_order_payload(store, "order.updated", confirmation).job_id is None
    changed = {**confirmation, "customer_note": "New information for the reviewer"}
    assert ingest_order_payload(store, "order.updated", changed).job_id is not None


def test_a_lost_response_does_not_add_a_second_note(store: InMemoryStore) -> None:
    decide(store, 1, "reject", "anna", "Address mismatch.", write_to_woo=True)
    shop, clock = FakeShop(), Clock()
    shop.lose_next_response = True  # WooCommerce added the note, but we never heard back
    client, _ = notes_client(shop)
    worker = Worker(store, build_handlers(store, notes=client), clock=clock)

    first = run_until_idle(worker)
    clock.now += timedelta(hours=1)
    second = run_until_idle(worker)

    assert [o.outcome for o in first + second] == ["retry", "succeeded"]
    assert len(shop.notes[1026]) == 1
    assert store.audit[-1]["details"]["created"] is False  # found again, not added again
    assert [a["action"] for a in store.audit].count("review.woo_note") == 1


def test_a_permission_error_kills_the_job_and_retry_failed_brings_it_back(store: InMemoryStore) -> None:
    decide(store, 1, "reject", "anna", "Address mismatch.", write_to_woo=True)
    shop = FakeShop()
    shop.outages.append(json_response({"code": "rest_forbidden"}, status=403))
    outcomes, _ = run(store, shop)
    assert [o.outcome for o in outcomes] == ["dead"]
    review = store.get_review(1)
    assert review is not None and review.woo_note_id is None

    assert store.requeue_dead_jobs(NOTE_JOB) == 1  # after giving the user the right role
    outcomes, _ = run(store, shop)
    assert [o.outcome for o in outcomes] == ["succeeded"] and len(shop.notes[1026]) == 1


def test_a_recorded_note_is_not_written_again(store: InMemoryStore) -> None:
    decide(store, 1, "reject", "anna", "Address mismatch.", write_to_woo=True)
    shop = FakeShop()
    run(store, shop)
    store.jobs[1].status = "queued"  # e.g. requeued after a crash, after it had finished
    outcomes, transport = run(store, shop)
    assert [o.outcome for o in outcomes] == ["succeeded"] and transport.requests == []


def test_without_notes_settings_the_worker_has_no_note_handler(store: InMemoryStore) -> None:
    assert NOTE_JOB not in build_handlers(store)
    client, _ = notes_client(FakeShop())
    assert NOTE_JOB in build_handlers(store, notes=client)


@pytest.mark.parametrize(("env", "enabled"), [
    ({"WOO_BASE_URL": SHOP, "WOO_NOTES_USER": "u", "WOO_NOTES_PASSWORD": "p"}, True),
    ({"WOO_BASE_URL": SHOP, "WOO_NOTES_USER": "u", "WOO_NOTES_PASSWORD": ""}, False),
    ({"WOO_BASE_URL": "", "WOO_NOTES_USER": "u", "WOO_NOTES_PASSWORD": "p"}, False),
])
def test_notes_are_on_only_with_url_user_and_password(env: dict[str, str], enabled: bool) -> None:
    assert Settings.from_env(env).woo_notes_enabled is enabled


def test_backfill_queues_notes_for_earlier_decisions_once(store: InMemoryStore) -> None:
    second, _ = store.open_review(1001, [{"code": "HIGH_VALUE"}])
    third, _ = store.open_review(1002, [{"code": "HIGH_VALUE"}])
    decide(store, 1, "reject", "anna", "Decided before notes were on.")
    decide(store, second, "approve", "anna", "Decided before notes were on.")
    decide(store, third, "reject", "anna", "Decided with notes on.", write_to_woo=True)
    store.open_review(1003, [{"code": "HIGH_VALUE"}])  # still pending: no note

    assert queue_missing_notes(store) == [1, second]
    assert queue_missing_notes(store) == []
    shop = FakeShop()
    outcomes, _ = run(store, shop)
    assert [o.outcome for o in outcomes] == ["succeeded"] * 3
    assert sorted(shop.notes) == [1001, 1002, 1026]

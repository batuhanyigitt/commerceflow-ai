"""Orchestration: what happens to a webhook, step by step. No HTTP, no SQL here.

Ingest (fast, inside the HTTP request): verify, normalize, store the event and enqueue a job, all in one
transaction. Processing (slow, in the worker): the job handlers below.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from commerceflow.domain.models import NormalizedOrder
from commerceflow.domain.normalize import InvalidOrderPayload, normalize_payload
from commerceflow.domain.rules import RuleConfig, RuleResult, evaluate
from commerceflow.integrations.woo_notes import WooReviewNotes
from commerceflow.jobs.retry import PermanentError
from commerceflow.jobs.worker import Handler
from commerceflow.llm.base import LLMError, LLMInvalidOutput, LLMProvider, LLMRefusal
from commerceflow.llm.redact import PIILeakError
from commerceflow.review.service import PROMPT_VERSION, ReviewService
from commerceflow.review.woo_note import NOTE_JOB, build_note, note_dedupe_key, note_marker
from commerceflow.security.webhook import verify
from commerceflow.store.base import EventRecord, NewJob, Store
from commerceflow.triage.service import TRIAGE_PROMPT_VERSION, TicketIn, TriageService, draft_warnings

log = logging.getLogger("commerceflow.pipeline")

ORDER_TOPICS = frozenset({"order.created", "order.updated"})


class IngestStatus(StrEnum):
    ACCEPTED = "accepted"
    DUPLICATE = "duplicate"
    PING = "ping"
    IGNORED_TOPIC = "ignored_topic"
    INVALID_SIGNATURE = "invalid_signature"
    INVALID_PAYLOAD = "invalid_payload"


@dataclass(frozen=True)
class IngestResult:
    status: IngestStatus
    event_id: str | None = None
    order_id: int | None = None
    job_id: int | None = None
    detail: str = ""


def compute_event_id(topic: str, order: NormalizedOrder) -> str:
    """Identity of an event = topic + order + fingerprint of the order state.

    The same state delivered twice (duplicate delivery, replay) -> same id -> stored once.
    Any meaningful change (status, totals, modified time, ...) -> a new id.
    """
    canonical = json.dumps(order.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    fingerprint = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    key = f"woocommerce|{topic}|{order.external_id}|{fingerprint}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]


def is_hold_confirmation(store: Store, order: NormalizedOrder, payload: dict[str, Any]) -> bool:
    metadata = payload.get("meta_data")
    if order.status != "on-hold" or not isinstance(metadata, list):
        return False
    for item in metadata:
        if not isinstance(item, dict) or item.get("key") != "commerceflow_hold_review_id":
            continue
        marker = str(item.get("value", ""))
        if not marker.isascii() or not marker.isdecimal() or len(marker) > 18:
            return False
        review = store.get_review(int(marker))
        if review is None or review.status != "rejected" or review.order_external_id != order.external_id:
            return False
        previous = store.get_order(order.external_id)
        if previous is None:
            return False
        job = store.get_job_by_dedupe_key(note_dedupe_key(review.id))
        if job is None or job.payload.get("hold_order") is not True:
            return False
        if previous.status != "on-hold" and job.status not in {"queued", "running"}:
            return False
        fields = {"status", "modified_at"}
        prior_state = NormalizedOrder.model_validate(previous.data).model_dump(exclude=fields)
        return prior_state == order.model_dump(exclude=fields)
    return False


def ingest_order_payload(store: Store, topic: str, payload: Any, delivery_id: str | None = None) -> IngestResult:
    """Shared by webhooks (after the signature check) and reconciliation (pulled from the REST API)."""
    try:
        if not isinstance(payload, dict):
            raise InvalidOrderPayload("payload is not a JSON object")
        order = normalize_payload(payload)
    except InvalidOrderPayload as exc:
        return IngestResult(IngestStatus.INVALID_PAYLOAD, detail=str(exc)[:300])

    event_id = compute_event_id(topic, order)
    event = EventRecord(event_id=event_id, topic=topic, external_order_id=order.external_id,
                        delivery_id=delivery_id, payload=payload)
    # The job is written in the SAME transaction as the event: never an event without its job.
    job = NewJob("process_order", {"external_id": order.external_id, "event_id": event_id},
                 dedupe_key=f"process_order:{event_id}")
    outcome = store.ingest_order_event(event, order, None if is_hold_confirmation(store, order, payload) else job)
    if not outcome.inserted:
        return IngestResult(IngestStatus.DUPLICATE, event_id, order.external_id)
    if not outcome.order_applied:
        log.info("order %s: older state ignored (out-of-order delivery)", order.external_id)
    return IngestResult(IngestStatus.ACCEPTED, event_id, order.external_id, outcome.job_id)


def ingest_woocommerce_webhook(store: Store, secret: str, body: bytes, headers: Mapping[str, str]) -> IngestResult:
    h = {k.lower(): v for k, v in headers.items()}

    # WooCommerce sends "webhook_id=<n>" (form-encoded) once when a webhook is created.
    # It carries no data; answer 2xx so the webhook stays active.
    if body.startswith(b"webhook_id="):
        return IngestResult(IngestStatus.PING)

    if not verify(body, h.get("x-wc-webhook-signature"), secret):
        log.warning("rejected webhook: bad signature (delivery=%s)", h.get("x-wc-webhook-delivery-id"))
        return IngestResult(IngestStatus.INVALID_SIGNATURE)

    topic = h.get("x-wc-webhook-topic", "")
    if topic not in ORDER_TOPICS:
        return IngestResult(IngestStatus.IGNORED_TOPIC, detail=topic)

    try:
        payload = json.loads(body)
    except ValueError as exc:  # JSONDecodeError is a ValueError
        return IngestResult(IngestStatus.INVALID_PAYLOAD, detail=str(exc)[:300])
    return ingest_order_payload(store, topic, payload, h.get("x-wc-webhook-delivery-id"))


# --- job handlers (run by the worker) ---------------------------------------------------------


@dataclass(frozen=True)
class ProcessResult:
    rules: RuleResult
    review_id: int | None


def process_order(store: Store, external_id: int, config: RuleConfig | None = None, *,
                  request_ai: bool = False) -> ProcessResult:
    """Evaluate the rules on the STORED order (the latest state we accepted); open or refresh a review.

    request_ai=True also queues an AI suggestion when the review has none (new review, or changed flags).

    Safe to run twice: the worker may run a job again after a crash.
    """
    stored = store.get_order(external_id)
    if stored is None:
        raise PermanentError(f"order {external_id} not found")
    order = NormalizedOrder.model_validate(stored.data)
    result = evaluate(order, config)
    store.save_rule_result(external_id, result)
    review_id = None
    if result.needs_review:
        review_id, created = store.open_review(external_id, [f.to_dict() for f in result.flags])
        log.info("order %s -> review %s (%s) flags=%s", external_id, review_id,
                 "new" if created else "updated", result.codes)
        if request_ai and request_ai_review(store, review_id):
            log.info("review %s: AI suggestion requested", review_id)
    return ProcessResult(rules=result, review_id=review_id)


def request_ai_review(store: Store, review_id: int, *, retry_failed: bool = False) -> bool:
    """Queue an AI suggestion for a review that has none. True if a job was queued.

    The review is marked 'pending' and the job is stored in one step. That status check is what prevents
    duplicate requests (a replayed event, two workers), so the job needs no dedupe key.
    """
    job = NewJob("ai_review", {"review_id": review_id})
    return store.request_review_ai(review_id, job, retry_failed=retry_failed) is not None


def run_ai_review(store: Store, service: ReviewService, review_id: int) -> str:
    """Attach an AI suggestion to a pending review. Returns the resulting ai_status. Safe to run twice."""
    review = store.get_review(review_id)
    if review is None:
        raise PermanentError(f"review {review_id} not found")
    if review.status != "pending" or review.ai_status == "done":
        return review.ai_status  # a human already decided, or a suggestion exists: nothing to do
    stored = store.get_order(review.order_external_id)
    if stored is None:
        raise PermanentError(f"order {review.order_external_id} not found")
    order = NormalizedOrder.model_validate(stored.data)
    try:
        suggestion = service.review(order, review.flags)
    except (LLMRefusal, LLMInvalidOutput, PIILeakError) as exc:
        # A problem with THIS order's answer, or our PII guard stopped the call. Expected now and then:
        # the review goes to a human without a suggestion. No alarm; the eval measures how often it happens.
        store.set_review_ai(review_id, "failed", ai_error=_describe(exc))
        log.warning("review %s: no AI suggestion (%s)", review_id, type(exc).__name__)
        return "failed"
    except LLMError as exc:
        # Bad key, no credit, unknown model: a SYSTEM problem that will hit every order. Say why on the
        # review, then re-raise: the job goes to the dead-letter list, where an engineer looks.
        store.set_review_ai(review_id, "failed", ai_error=_describe(exc))
        raise
    # LLMTransientError (rate limit, timeout, overload) is not caught here: the worker retries it.
    store.set_review_ai(review_id, "done", ai_result={
        **suggestion.model_dump(), "prompt_version": PROMPT_VERSION,
        "provider": service.provider.name, "model": service.provider.model,
    })
    log.info("review %s (order %s): AI suggests %s (risk=%s, note=%s)", review_id, review.order_external_id,
             suggestion.suggested_action, suggestion.risk_level, suggestion.customer_note_assessment)
    return "done"


def _describe(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"[:500]


def _job_int(payload: dict[str, Any], key: str) -> int:
    try:
        return int(payload[key])
    except (KeyError, TypeError, ValueError) as exc:  # a malformed job will be malformed every time
        raise PermanentError(f"bad job payload: {exc!r}") from exc


def run_triage(store: Store, service: TriageService, ticket_id: int) -> None:
    ticket = store.get_ticket(ticket_id)
    if ticket is None:
        raise PermanentError(f"ticket {ticket_id} not found")
    if ticket.status != "new":
        return

    try:
        triage = service.triage(TicketIn(
            subject=ticket.subject, body=ticket.body, order_id=ticket.order_external_id,
        ))
    except (LLMRefusal, LLMInvalidOutput) as exc:
        store.set_ticket_triage(ticket_id, "failed", error=type(exc).__name__)
        return

    store.set_ticket_triage(ticket_id, "triaged", {
        **triage.model_dump(),
        "warnings": draft_warnings(triage),
        "prompt_version": TRIAGE_PROMPT_VERSION,
        "provider": service.provider.name,
        "model": service.provider.model,
    })


def write_review_note(store: Store, notes: WooReviewNotes, review_id: int, *, hold_order: bool = False) -> None:
    """Puts the decision on the WooCommerce order as a private note. Safe to run twice: the endpoint
    finds the earlier note by its marker instead of adding another."""
    review = store.get_review(review_id)
    if review is None:
        raise PermanentError(f"review {review_id} not found")
    if review.woo_note_id is not None:
        return
    try:
        text = build_note(review)
    except ValueError as exc:
        raise PermanentError(str(exc)) from exc
    hold_order = hold_order and review.status == "rejected"
    previous = store.get_order(review.order_external_id) if hold_order else None
    result = notes.add_review_note(review.order_external_id, note_marker(review.id), text, hold_order=hold_order)
    hold_from = previous.modified_at if previous is not None and result.order_on_hold else None
    store.record_review_note(review.id, result.note_id, result.created, hold_from=hold_from)
    log.info("review %s: WooCommerce note %s on order %s (%s)", review.id, result.note_id,
             review.order_external_id, "added" if result.created else "already there")


def build_handlers(store: Store, rule_config: RuleConfig | None = None, *,
                   provider: LLMProvider | None = None,
                   notes: WooReviewNotes | None = None) -> dict[str, Handler]:
    """provider=None: rules only. No AI jobs are queued, so none can fail for lack of a handler.
    notes=None: decisions stay in CommerceFlow; the API queues no note jobs when WOO_NOTES_* is unset."""

    def handle_process_order(payload: dict[str, Any]) -> None:
        process_order(store, _job_int(payload, "external_id"), rule_config, request_ai=provider is not None)

    handlers: dict[str, Handler] = {"process_order": handle_process_order}
    if provider is not None:
        service = ReviewService(provider)

        def handle_ai_review(payload: dict[str, Any]) -> None:
            run_ai_review(store, service, _job_int(payload, "review_id"))

        handlers["ai_review"] = handle_ai_review
        triage_service = TriageService(provider)

        def handle_triage(payload: dict[str, Any]) -> None:
            run_triage(store, triage_service, _job_int(payload, "ticket_id"))

        handlers["triage_ticket"] = handle_triage
    if notes is not None:
        writer = notes

        def handle_review_note(payload: dict[str, Any]) -> None:
            write_review_note(store, writer, _job_int(payload, "review_id"),
                              hold_order=payload.get("hold_order") is True)

        handlers[NOTE_JOB] = handle_review_note
    return handlers

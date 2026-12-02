"""Orchestration: what happens to a webhook, step by step. No HTTP, no SQL here."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from commerceflow.domain.models import NormalizedOrder
from commerceflow.domain.normalize import InvalidOrderPayload, normalize_payload
from commerceflow.security.webhook import verify
from commerceflow.store.base import EventRecord, Store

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
    detail: str = ""


def compute_event_id(topic: str, order: NormalizedOrder) -> str:
    """Identity of an event = topic + order + fingerprint of the order state.

    The same state delivered twice (retry, double click, replay) -> same id -> stored once.
    Any meaningful change (status, totals, modified time, ...) -> a new id.
    """
    canonical = json.dumps(order.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    fingerprint = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    key = f"woocommerce|{topic}|{order.external_id}|{fingerprint}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]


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
        if not isinstance(payload, dict):
            raise InvalidOrderPayload("payload is not a JSON object")
        order = normalize_payload(payload)
    except (ValueError, InvalidOrderPayload) as exc:  # JSONDecodeError is a ValueError
        return IngestResult(IngestStatus.INVALID_PAYLOAD, detail=str(exc)[:300])

    event = EventRecord(
        event_id=compute_event_id(topic, order),
        topic=topic,
        external_order_id=order.external_id,
        delivery_id=h.get("x-wc-webhook-delivery-id"),
        payload=payload,
    )
    outcome = store.ingest_order_event(event, order)
    if not outcome.inserted:
        return IngestResult(IngestStatus.DUPLICATE, event.event_id, order.external_id)
    if not outcome.order_applied:
        log.info("order %s: older state ignored (out-of-order delivery)", order.external_id)
    return IngestResult(IngestStatus.ACCEPTED, event.event_id, order.external_id)

"""Writes private decision notes and holds eligible rejected WooCommerce orders.

It talks to one endpoint, added by woo/mu-plugins/commerceflow-review-notes.php, with its own credentials (a
user with the "CommerceFlow note writer" role). The endpoint limits status changes to an order hold for a
rejection. WooCommerce's own notes API would need publish_shop_orders, which also allows creating orders and refunds.

No retry loop here: the note is written by a job, and the worker retries transient failures with backoff.
"""

from __future__ import annotations

from dataclasses import dataclass

from commerceflow.http import HttpTransport, TransportError
from commerceflow.integrations.woo_client import WooApiError
from commerceflow.jobs.retry import TransientError, is_transient_status, parse_retry_after

ROUTE = "/wp-json/commerceflow/v1/orders/{order_id}/review-notes"

HINTS = {
    "rest_no_route": "the commerceflow-review-notes mu-plugin is not active on the store",
    "rest_forbidden": "the notes user needs the 'CommerceFlow note writer' role",
    "incorrect_password": "the notes user's application password is wrong",
    "invalid_username": "the notes user does not exist",
    "commerceflow_order_not_found": "the order does not exist in WooCommerce",
}


@dataclass(frozen=True)
class NoteResult:
    note_id: int
    created: bool  # False: a note with the same marker was already there, nothing was added
    order_on_hold: bool = False


class WooReviewNotes:
    def __init__(self, base_url: str, user: str, password: str, transport: HttpTransport, *,
                 timeout: float = 10.0) -> None:
        self.base = base_url.rstrip("/")
        self.auth = (user, password)
        self.transport = transport
        self.timeout = timeout

    def add_review_note(self, order_id: int, marker: str, note: str, *, hold_order: bool = False) -> NoteResult:
        url = self.base + ROUTE.format(order_id=order_id)
        payload: dict[str, str | bool] = {"marker": marker, "note": note}
        if hold_order:
            payload["hold_order"] = True
        try:
            resp = self.transport.request("POST", url, json=payload,
                                          auth=self.auth, timeout=self.timeout)
        except TransportError as exc:  # includes timeouts: the note may or may not exist; the retry finds out
            raise TransientError(f"network error: {exc}") from exc
        if is_transient_status(resp.status):
            raise TransientError(f"HTTP {resp.status}", retry_after=parse_retry_after(resp.headers.get("retry-after")))
        if resp.status >= 400:
            raise WooApiError(resp.status, _explain(resp.status, resp.text(300)))
        try:
            data = resp.json()
            if hold_order and data.get("hold_acknowledged") is not True:
                raise ValueError("WooCommerce did not acknowledge the hold request")
            return NoteResult(note_id=int(data["note_id"]), created=bool(data["created"]),
                              order_on_hold=hold_order and data.get("order_status") == "on-hold")
        except (ValueError, KeyError, TypeError) as exc:
            raise WooApiError(resp.status, f"unexpected response: {resp.text(200)}") from exc


def _explain(status: int, body: str) -> str:
    for code, hint in HINTS.items():
        if f'"{code}"' in body:
            return f"{hint} ({code})"
    if status in (401, 403):
        return f"the notes user cannot write review notes: {body}"
    return body

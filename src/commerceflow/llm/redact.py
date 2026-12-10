"""What the model is allowed to see.

The model judges ORDER RISK. For that it needs amounts, countries, products, rule flags and the customer's
note. It does not need names, e-mails, phone numbers, street addresses or IP addresses — so it never gets
them. Two layers:

1. `order_view` builds the prompt data from an allow-list of fields (no PII fields at all).
2. `assert_no_pii` checks the final prompt text for the customer's identifiers before anything is sent.
   If something slipped through (e.g. an e-mail typed into the order note), we refuse to send.
"""

from __future__ import annotations

import re
from typing import Any

from commerceflow.domain.models import Customer, NormalizedOrder
from commerceflow.jobs.retry import PermanentError

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
PHONE_CANDIDATE = re.compile(r"\+?\d[\d\s().-]{7,}\d")
MIN_PHONE_DIGITS = 9  # shorter digit runs are dates, postcodes, amounts, order numbers


class PIILeakError(PermanentError):
    pass


def _name_tokens(customer: Customer) -> list[str]:
    return [t for t in re.split(r"\s+", customer.name) if len(t) >= 3]


def _scrub_phone(match: re.Match[str]) -> str:
    digits = sum(ch.isdigit() for ch in match.group())
    return "[phone]" if digits >= MIN_PHONE_DIGITS else match.group()


def scrub_free_text(text: str) -> str:
    """Mask email addresses and phone numbers in text without a customer record."""
    text = EMAIL.sub("[email]", text)
    return PHONE_CANDIDATE.sub(_scrub_phone, text)


def scrub_text(text: str, customer: Customer) -> str:
    """Remove obvious identifiers from free text (customer notes are written by customers!)."""
    text = scrub_free_text(text)
    for token in _name_tokens(customer):
        text = re.sub(rf"\b{re.escape(token)}\b", "[name]", text, flags=re.IGNORECASE)
    return text


def order_view(order: NormalizedOrder, flags: list[dict[str, Any]]) -> dict[str, Any]:
    """Allow-list view of an order for the LLM. Add a field here only if the model really needs it."""
    return {
        "order_id": order.external_id,
        "status": order.status,
        "currency": order.currency,
        "total": str(order.total),
        "lines_total": str(order.lines_total),
        "fees_total": str(order.fees_total),
        "shipping_total": str(order.shipping_total),
        "tax_total": str(order.tax_total),
        "payment_method": order.payment_method,
        "billing_country": order.billing_country,
        "shipping_country": order.shipping_country,
        "lines": [
            {"sku": li.sku, "name": li.name, "quantity": li.quantity,
             "unit_price": str(li.unit_price), "line_total": str(li.line_total)}
            for li in order.lines
        ],
        "customer_note": scrub_text(order.customer_note, order.customer),
        "rule_flags": [{"code": f["code"], "detail": f["detail"]} for f in flags],
    }


def assert_no_pii(text: str, customer: Customer) -> None:
    """Last line of defence, run on the exact text we are about to send. Fails closed."""
    needles = [customer.email, customer.phone, customer.ip_address, customer.name,
               customer.billing_address, customer.shipping_address]
    street_parts = [a.split(",")[0] for a in (customer.billing_address, customer.shipping_address)]
    for needle in [n for n in needles + street_parts if n and len(n) >= 5]:
        if needle.lower() in text.lower():
            raise PIILeakError("prompt contains customer personal data; refusing to send")
    for token in _name_tokens(customer):
        if re.search(rf"\b{re.escape(token)}\b", text, flags=re.IGNORECASE):
            raise PIILeakError("prompt contains the customer's name; refusing to send")

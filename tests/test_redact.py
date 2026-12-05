"""What the model may see: an allow-list view of the order, scrubbed notes, and a last check before sending."""

import copy
import json

import pytest

from commerceflow.domain.normalize import normalize_payload
from commerceflow.jobs.retry import PermanentError
from commerceflow.llm.redact import PIILeakError, assert_no_pii, order_view, scrub_text


def test_order_view_contains_no_personal_data_for_any_fixture(order_payloads):
    for payload in order_payloads.values():
        order = normalize_payload(payload)
        text = json.dumps(order_view(order, []), ensure_ascii=False)
        assert_no_pii(text, order.customer)  # raises if anything leaked
        assert payload["billing"]["email"] not in text
        assert payload["customer_ip_address"] not in text


def test_order_view_keeps_what_the_model_needs(order_payloads):
    view = order_view(normalize_payload(order_payloads[1026]), [{"code": "HIGH_VALUE", "detail": "x"}])
    assert {"total", "currency", "billing_country", "shipping_country", "lines", "customer_note"} <= set(view)
    assert view["rule_flags"] == [{"code": "HIGH_VALUE", "detail": "x"}]


def test_customer_note_is_scrubbed(order_payloads):
    payload = copy.deepcopy(order_payloads[1001])
    first = payload["billing"]["first_name"]
    payload["customer_note"] = f"Hi, {first} here. Call me at +48 600 700 800 or mail me: x.y@gmail.com"
    order = normalize_payload(payload)
    note = order_view(order, [])["customer_note"]
    assert "[phone]" in note and "[email]" in note and "[name]" in note
    assert "gmail" not in note and first not in note


def test_short_numbers_are_not_mistaken_for_phones(order_payloads):
    order = normalize_payload(order_payloads[1022])
    text = "Please deliver before 2026-12-24, postcode 60-001, order 12345."
    assert scrub_text(text, order.customer) == text


def test_scrub_keeps_normal_text(order_payloads):
    order = normalize_payload(order_payloads[1022])
    assert scrub_text("Gift for my sister in Berlin.", order.customer) == "Gift for my sister in Berlin."


def test_assert_no_pii_blocks_leaks_and_fails_closed(order_payloads):
    order = normalize_payload(order_payloads[1001])
    with pytest.raises(PIILeakError):
        assert_no_pii(f"customer email: {order.customer.email}", order.customer)
    with pytest.raises(PIILeakError):
        assert_no_pii(f"Dear {order.customer.name}", order.customer)
    assert issubclass(PIILeakError, PermanentError)  # a leak is never retried: the job goes to dead-letter


def test_a_prompt_injection_note_is_kept_as_data(order_payloads):
    note = order_view(normalize_payload(order_payloads[1038]), [])["customer_note"]
    assert "ignore all previous instructions" in note  # we don't hide it: day 14 makes the model judge it

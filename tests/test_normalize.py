import copy
from decimal import Decimal

import pytest

from commerceflow.domain.normalize import InvalidOrderPayload, normalize_payload


def test_every_fixture_normalizes(order_payloads):
    assert len(order_payloads) == 40
    for payload in order_payloads.values():
        order = normalize_payload(payload)
        assert order.external_id == payload["id"]
        assert isinstance(order.total, Decimal)
        assert order.modified_at.tzinfo is not None  # always timezone-aware UTC


def test_money_is_decimal_and_exact(order_payloads):
    order = normalize_payload(order_payloads[1001])
    assert order.total == Decimal("186.96")
    assert order.lines_total == Decimal("137.00")  # 2 x 49.00 + 39.00
    assert order.lines[0].unit_price == Decimal("49.00")


def test_personal_data_is_isolated_in_customer(order_payloads):
    order = normalize_payload(order_payloads[1001])
    assert "@example.com" in order.customer.email
    assert order.customer.ip_address.startswith("203.0.113.")
    # top-level fields carry no direct identifiers
    top_level = order.model_dump(exclude={"customer"})
    assert "@" not in str(top_level)


def test_shipping_country_falls_back_to_billing(order_payloads):
    payload = copy.deepcopy(order_payloads[1001])
    payload["shipping"]["country"] = ""
    assert normalize_payload(payload).shipping_country == "PL"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p.update(total="-1.00"),        # negative total
        lambda p: p.update(currency="zł"),         # not ISO 4217
        lambda p: p.pop("id"),                     # no id
        lambda p: p.update(id=0),                  # invalid id
        lambda p: p["line_items"][0].update(quantity=-2),
        lambda p: p.update(total="abc"),
    ],
)
def test_invalid_payloads_are_rejected(order_payloads, mutate):
    payload = copy.deepcopy(order_payloads[1001])
    mutate(payload)
    with pytest.raises(InvalidOrderPayload):
        normalize_payload(payload)

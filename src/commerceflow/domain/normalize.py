"""WooCommerce payload -> NormalizedOrder."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from commerceflow.domain.models import Customer, NormalizedOrder, OrderLine, WooAddress, WooOrder


class InvalidOrderPayload(ValueError):
    """The payload is not an order we can process (bad JSON shape, negative total, ...)."""


def _utc(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.now(UTC)
    # WooCommerce *_gmt fields come without an offset but are UTC.
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _address(a: WooAddress) -> str:
    parts = [a.address_1, a.address_2, a.postcode, a.city, a.country]
    return ", ".join(p for p in parts if p)


def parse_woo_order(payload: dict[str, Any]) -> WooOrder:
    try:
        return WooOrder.model_validate(payload)
    except Exception as exc:  # pydantic.ValidationError -> our domain error
        raise InvalidOrderPayload(str(exc)) from exc


def normalize(woo: WooOrder) -> NormalizedOrder:
    lines = tuple(
        OrderLine(
            sku=li.sku or f"product-{li.product_id}",
            name=li.name,
            quantity=li.quantity,
            unit_price=(li.subtotal / li.quantity) if li.quantity else Decimal("0"),
            line_total=li.total,
        )
        for li in woo.line_items
    )
    created = _utc(woo.date_created_gmt)
    modified = _utc(woo.date_modified_gmt) if woo.date_modified_gmt else created
    return NormalizedOrder(
        external_id=woo.id,
        number=woo.number or str(woo.id),
        status=woo.status,
        currency=woo.currency,
        total=woo.total,
        lines_total=sum((li.total for li in woo.line_items), Decimal("0")),
        fees_total=sum((f.total for f in woo.fee_lines), Decimal("0")),
        shipping_total=woo.shipping_total,
        tax_total=woo.total_tax,
        discount_total=woo.discount_total,
        created_at=created,
        modified_at=modified,
        payment_method=woo.payment_method,
        billing_country=woo.billing.country.upper(),
        shipping_country=(woo.shipping.country or woo.billing.country).upper(),
        customer_note=woo.customer_note.strip(),
        lines=lines,
        customer=Customer(
            name=f"{woo.billing.first_name} {woo.billing.last_name}".strip(),
            email=woo.billing.email or "",
            phone=woo.billing.phone or "",
            billing_address=_address(woo.billing),
            shipping_address=_address(woo.shipping),
            ip_address=woo.customer_ip_address,
        ),
    )


def normalize_payload(payload: dict[str, Any]) -> NormalizedOrder:
    return normalize(parse_woo_order(payload))

"""Order models.

Two layers on purpose:

* `Woo*` models mirror the subset of the WooCommerce REST/webhook payload we use. They ignore unknown
  fields (WooCommerce sends a lot) but validate the ones we rely on.
* `NormalizedOrder` is OUR contract. The rest of the system only sees this. If we add Shopify later,
  we write a second normalizer and nothing downstream changes.

Money is always Decimal. Never float.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator

KNOWN_STATUSES = frozenset(
    {"pending", "processing", "on-hold", "completed", "cancelled", "refunded", "failed", "checkout-draft"}
)


class _WooBase(BaseModel):
    model_config = ConfigDict(extra="ignore")


class WooAddress(_WooBase):
    first_name: str = ""
    last_name: str = ""
    company: str = ""
    address_1: str = ""
    address_2: str = ""
    city: str = ""
    state: str = ""
    postcode: str = ""
    country: str = ""
    email: str | None = None
    phone: str | None = None


class WooLineItem(_WooBase):
    id: int
    name: str
    product_id: int
    variation_id: int = 0
    quantity: int = Field(ge=0)
    sku: str | None = ""
    subtotal: Decimal
    total: Decimal


class WooShippingLine(_WooBase):
    method_id: str = ""
    method_title: str = ""
    total: Decimal = Decimal("0")


class WooFeeLine(_WooBase):
    name: str = ""
    total: Decimal = Decimal("0")


class WooOrder(_WooBase):
    id: int = Field(gt=0)
    number: str | None = None
    status: str = Field(min_length=1)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    total: Decimal = Field(ge=0)
    total_tax: Decimal = Decimal("0")
    shipping_total: Decimal = Decimal("0")
    discount_total: Decimal = Decimal("0")
    date_created_gmt: datetime | None = None
    date_modified_gmt: datetime | None = None
    payment_method: str = ""
    payment_method_title: str = ""
    customer_id: int = 0
    customer_ip_address: str = ""
    customer_note: str = ""
    billing: WooAddress = WooAddress()
    shipping: WooAddress = WooAddress()
    line_items: list[WooLineItem] = Field(default_factory=list)
    shipping_lines: list[WooShippingLine] = Field(default_factory=list)
    fee_lines: list[WooFeeLine] = Field(default_factory=list)

    @field_validator("currency", mode="before")
    @classmethod
    def upper_currency(cls, v: object) -> object:
        return v.upper() if isinstance(v, str) else v


class OrderLine(BaseModel):
    model_config = ConfigDict(frozen=True)

    sku: str
    name: str
    quantity: int
    unit_price: Decimal
    line_total: Decimal


class Customer(BaseModel):
    """Personal data. Stored, shown to authorized operators, NEVER sent to an LLM."""

    model_config = ConfigDict(frozen=True)

    name: str
    email: str
    phone: str
    billing_address: str
    shipping_address: str
    ip_address: str


class NormalizedOrder(BaseModel):
    model_config = ConfigDict(frozen=True)

    external_id: int
    number: str
    status: str
    currency: str
    total: Decimal
    lines_total: Decimal
    fees_total: Decimal
    shipping_total: Decimal
    tax_total: Decimal
    discount_total: Decimal
    created_at: datetime
    modified_at: datetime
    payment_method: str
    billing_country: str
    shipping_country: str
    customer_note: str
    lines: tuple[OrderLine, ...]
    customer: Customer

    @property
    def status_is_known(self) -> bool:
        return self.status in KNOWN_STATUSES

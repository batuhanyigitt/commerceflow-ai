"""Read-only shipment lookup for the synthetic demo."""

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from commerceflow.tools.order_tools import OrderIdArgs
from commerceflow.tools.registry import ToolNotFound, ToolSpec


class ShipmentSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    order_id: int = Field(gt=0, lt=10**9)
    status: Literal["preparing", "in_transit", "delivered"]
    carrier: str | None = Field(max_length=80)
    tracking_number: str | None = Field(max_length=80)


def get_shipment_tool(shipments: Mapping[int, ShipmentSummary]) -> ToolSpec:
    def lookup(args: BaseModel) -> dict[str, Any]:
        if not isinstance(args, OrderIdArgs):
            raise TypeError("expected validated order arguments")

        shipment = shipments.get(args.order_id)
        if shipment is None:
            raise ToolNotFound

        return shipment.model_dump(mode="json")

    return ToolSpec(
        name="get_shipment",
        description="Read the shipment status, carrier and tracking number for a WooCommerce order.",
        args_model=OrderIdArgs,
        scope="shipments:read",
        handler=lookup,
    )

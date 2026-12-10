"""Read-only order tools backed by the existing order store."""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from commerceflow.store.base import Store
from commerceflow.tools.registry import ToolNotFound, ToolSpec


class OrderIdArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: int = Field(gt=0, lt=10**9, description="WooCommerce order ID")


def get_order_tool(store: Store) -> ToolSpec:
    def lookup(args: BaseModel) -> dict[str, Any]:
        if not isinstance(args, OrderIdArgs):
            raise TypeError("expected validated order arguments")

        order = store.get_order(args.order_id)
        if order is None:
            raise ToolNotFound

        return {
            "order_id": order.external_id,
            "status": order.status,
            "currency": order.currency,
            "total": order.total,
            "created_at": order.data["created_at"],
            "shipping_country": order.data["shipping_country"],
            "items": [
                {"sku": line["sku"], "quantity": line["quantity"]}
                for line in order.data["lines"]
            ],
            "route": order.extra.get("route"),
            "needs_review": order.extra.get("needs_review"),
        }

    return ToolSpec(
        name="get_order",
        description="Read the status and operational summary of a WooCommerce order.",
        args_model=OrderIdArgs,
        scope="orders:read",
        handler=lookup,
    )

"""Run a deterministic tool call against synthetic demo data."""

import json
from pathlib import Path

from pydantic import TypeAdapter

from commerceflow.pipeline import IngestStatus, ingest_order_payload
from commerceflow.store.memory import InMemoryStore
from commerceflow.tools.assistant import ModelTurn, ToolCall, ToolExchange, run_assistant
from commerceflow.tools.order_tools import get_order_tool
from commerceflow.tools.registry import ToolDefinition, ToolExecutor
from commerceflow.tools.shipment_tools import ShipmentSummary, get_shipment_tool


class DemoModel:
    def __init__(self, tool_name: str, order_id: int) -> None:
        self.call = ToolCall("demo-1", tool_name, {"order_id": order_id})

    def next_turn(
        self, *, system: str, question: str, tools: tuple[ToolDefinition, ...],
        history: tuple[ToolExchange, ...],
    ) -> ModelTurn:
        if history:
            return ModelTurn(text=json.dumps(history[-1].results[0], ensure_ascii=False))
        return ModelTurn(calls=(self.call,))


def build_demo_executor(
    order_id: int, scopes: frozenset[str], *, additional_order_ids: tuple[int, ...] = (),
) -> ToolExecutor:
    store = InMemoryStore()
    selected_ids = {order_id, *additional_order_ids}
    for selected_id in sorted(selected_ids):
        order_file = Path("fixtures/orders") / f"order_{selected_id}.json"
        if order_file.is_file():
            payload = json.loads(order_file.read_text(encoding="utf-8"))
            if ingest_order_payload(store, "order.created", payload).status != IngestStatus.ACCEPTED:
                raise ValueError("invalid demo order fixture")

    shipments = TypeAdapter(list[ShipmentSummary]).validate_json(
        Path("fixtures/shipments.json").read_bytes()
    )
    selected_shipments = {item.order_id: item for item in shipments if item.order_id in selected_ids}
    specs = get_order_tool(store), get_shipment_tool(selected_shipments)
    return ToolExecutor({spec.name: spec for spec in specs}, scopes)


def run_demo(tool_name: str, order_id: int, scopes: frozenset[str]) -> int:
    executor = build_demo_executor(order_id, scopes)
    result = run_assistant(DemoModel(tool_name, order_id), executor, "Read synthetic demo data")
    print(result.text or result.stopped_reason)
    return 0 if executor.attempts and executor.attempts[-1].outcome == "ok" else 1

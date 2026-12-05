"""Wraps any provider and records every call (success or failure) with latency, tokens and cost.

Prices are configuration (LLM_PRICE_IN_PER_MTOK / LLM_PRICE_OUT_PER_MTOK) because they change. Copy them
from your provider's pricing page; if they are empty, cost is recorded as unknown instead of guessed.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from commerceflow.llm.base import LLMProvider, LLMResult
from commerceflow.store.base import LLMCallRecord, Store

MILLION = Decimal(1_000_000)


@dataclass(frozen=True)
class Pricing:
    input_per_mtok: Decimal | None = None
    output_per_mtok: Decimal | None = None

    def estimate(self, input_tokens: int | None, output_tokens: int | None) -> Decimal | None:
        if self.input_per_mtok is None or self.output_per_mtok is None:
            return None
        if input_tokens is None or output_tokens is None:
            return None
        return (Decimal(input_tokens) * self.input_per_mtok + Decimal(output_tokens) * self.output_per_mtok) / MILLION


class MeteredProvider:
    def __init__(self, inner: LLMProvider, store: Store, purpose: str, pricing: Pricing | None = None) -> None:
        self.inner, self.store, self.purpose = inner, store, purpose
        self.pricing = pricing or Pricing()

    @property
    def name(self) -> str:
        return self.inner.name

    @property
    def model(self) -> str:
        return self.inner.model

    def complete_json(self, *, system: str, user: str, schema: dict[str, Any], schema_name: str) -> LLMResult:
        try:
            result = self.inner.complete_json(system=system, user=user, schema=schema, schema_name=schema_name)
        except Exception as exc:
            self.store.record_llm_call(LLMCallRecord(
                provider=self.name, model=self.model, purpose=self.purpose, outcome=type(exc).__name__,
                error=str(exc)[:500]))
            raise
        self.store.record_llm_call(LLMCallRecord(
            provider=result.provider, model=result.model, purpose=self.purpose, outcome="ok",
            latency_ms=result.latency_ms, input_tokens=result.input_tokens, output_tokens=result.output_tokens,
            cost_estimate=self.pricing.estimate(result.input_tokens, result.output_tokens)))
        return result

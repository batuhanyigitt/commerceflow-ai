"""The shape of an AI risk review. This is a contract, not a suggestion: anything else is rejected."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Action = Literal["approve", "request_info", "hold", "escalate"]
RiskLevel = Literal["low", "medium", "high"]
NoteAssessment = Literal["none", "explains_flags", "unrelated", "suspicious"]


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: str = Field(max_length=80, description="Exact JSON path in the order data, e.g. total, lines[0].quantity")
    observation: str = Field(max_length=300)


class RiskReview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    risk_level: RiskLevel
    suggested_action: Action
    customer_note_assessment: NoteAssessment
    reasons: list[str] = Field(min_length=1, max_length=5)
    evidence: list[Evidence] = Field(min_length=1, max_length=6)

    @field_validator("risk_level", "suggested_action", "customer_note_assessment", mode="before")
    @classmethod
    def _lower_case(cls, value: Any) -> Any:
        # Structured outputs do not guarantee the capitalization of enum values ("Hold" instead of "hold").
        # Compare case-insensitively. A value that is not in the list is still rejected.
        return value.strip().lower() if isinstance(value, str) else value

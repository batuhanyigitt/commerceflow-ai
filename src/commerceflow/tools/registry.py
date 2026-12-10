"""Validate and authorize tool calls before invoking a handler."""

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ValidationError

from commerceflow.llm.base import provider_schema

log = logging.getLogger(__name__)


class ToolNotFound(Exception):
    """The requested record does not exist in the caller's authorized data."""


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    description: str
    parameters: dict[str, Any]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    scope: str
    handler: Callable[[BaseModel], dict[str, Any]]

    def definition(self) -> ToolDefinition:
        return ToolDefinition(self.name, self.description, provider_schema(self.args_model))


@dataclass(frozen=True)
class ToolAttempt:
    name: str | None
    outcome: str


@dataclass
class ToolExecutor:
    tools: Mapping[str, ToolSpec]
    granted_scopes: frozenset[str]
    attempts: list[ToolAttempt] = field(default_factory=list, init=False)

    def definitions(self) -> list[ToolDefinition]:
        return [spec.definition() for spec in self.tools.values()]

    def _record(self, name: str | None, outcome: str, response: dict[str, Any]) -> dict[str, Any]:
        self.attempts.append(ToolAttempt(name, outcome))
        return response

    def execute(self, name: str, raw_args: dict[str, Any]) -> dict[str, Any]:
        spec = self.tools.get(name)
        if spec is None:
            return self._record(None, "unknown_tool", {"error": "unknown_tool"})
        if spec.scope not in self.granted_scopes:
            return self._record(spec.name, "forbidden", {"error": "forbidden"})

        if raw_args.keys() - spec.args_model.model_fields.keys():
            return self._record(spec.name, "invalid_arguments", {"error": "invalid_arguments"})
        try:
            args = spec.args_model.model_validate(raw_args, strict=True)
        except ValidationError:
            return self._record(spec.name, "invalid_arguments", {"error": "invalid_arguments"})

        try:
            result = spec.handler(args)
        except ToolNotFound:
            return self._record(spec.name, "not_found", {"error": "not_found"})
        except Exception as exc:
            log.error("tool %s failed: %s", spec.name, type(exc).__name__)
            return self._record(spec.name, "error", {"error": "tool_failed"})
        return self._record(spec.name, "ok", result)

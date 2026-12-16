"""Shared data types."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

Role = Literal["system", "user", "assistant", "tool"]


@dataclass(frozen=True)
class User:
    id: str
    name: str
    email: str = ""
    roles: frozenset[str] = frozenset()
    groups: frozenset[str] = frozenset()
    external_id: str = ""
    active: bool = True

    def has_role(self, role: str) -> bool:
        return role in self.roles

    def has_group(self, group: str) -> bool:
        return group in self.groups

    @property
    def token_subject(self) -> str:
        return self.external_id or self.id


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    parse_error: str | None = None


@dataclass(frozen=True)
class ToolSpec:
    """A tool as presented to the LLM. ``name`` is namespaced (server_tool)."""

    name: str
    description: str
    parameters: dict[str, Any]
    server: str
    tool: str


@dataclass
class Message:
    role: Role
    content: str | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_call_id: str | None = None


@dataclass
class LLMResponse:
    content: str | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    model: str = "unknown"
    prompt_tokens: int = 0
    completion_tokens: int = 0
    usage_source: str = "provider"

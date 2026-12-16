"""LLM provider types and the scripted test provider."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Protocol

from .models import LLMResponse, Message, ToolCall, ToolSpec


class LLMError(Exception):
    """A provider failure with an explicit retry classification."""

    def __init__(
        self,
        message: str,
        *,
        retryable: bool = False,
        retry_after: float | None = None,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.retry_after = retry_after
        self.status_code = status_code


class LLMTimeout(LLMError):
    def __init__(self, message: str = "provider timed out") -> None:
        super().__init__(message, retryable=True)


class LLMNotConfigured(LLMError):
    pass


class LLMProvider(Protocol):
    model: str

    async def complete(
        self, messages: list[Message], tools: list[ToolSpec]
    ) -> LLMResponse: ...


def estimate_tokens(text: str) -> int:
    """Rough token estimate (about 4 characters per token)."""

    return max(1, len(text) // 4)


def estimate_prompt_tokens(messages: list[Message], tools: list[ToolSpec]) -> int:
    chunks: list[str] = []
    for message in messages:
        chunks.append(message.role)
        chunks.append(message.content or "")
        if message.tool_calls:
            chunks.append(
                json.dumps(
                    [
                        {"name": call.name, "arguments": call.arguments}
                        for call in message.tool_calls
                    ]
                )
            )
        if message.tool_call_id:
            chunks.append(message.tool_call_id)
    chunks.append(
        json.dumps(
            [
                {"name": t.name, "description": t.description, "parameters": t.parameters}
                for t in tools
            ]
        )
    )
    return sum(estimate_tokens(chunk) for chunk in chunks)


def estimate_completion_tokens(content: str | None, tool_calls: list[ToolCall]) -> int:
    payload = content or ""
    if tool_calls:
        payload += json.dumps(
            [{"name": c.name, "arguments": c.arguments} for c in tool_calls]
        )
    return estimate_tokens(payload)


@dataclass(frozen=True)
class ScriptedStep:
    tool_calls: tuple[ToolCall, ...] = ()
    final: str | None = None


@dataclass
class ScriptedProvider:
    steps: list[ScriptedStep] = field(default_factory=list)
    model: str = "scripted"
    provider_name: str = "scripted"

    def __post_init__(self) -> None:
        self._index = 0

    async def complete(
        self, messages: list[Message], tools: list[ToolSpec]
    ) -> LLMResponse:
        if self._index >= len(self.steps):
            return LLMResponse(
                content="(scripted provider: plan exhausted)",
                model=self.model,
                usage_source="estimated",
            )
        step = self.steps[self._index]
        self._index += 1
        return LLMResponse(
            content=step.final,
            tool_calls=list(step.tool_calls),
            model=self.model,
            prompt_tokens=estimate_prompt_tokens(messages, tools),
            completion_tokens=estimate_completion_tokens(
                step.final, list(step.tool_calls)
            ),
            usage_source="estimated",
        )


def steps_from_plan(plan: list[dict[str, Any]]) -> list[ScriptedStep]:
    """Build scripted steps from a plan."""

    steps: list[ScriptedStep] = []
    counter = 0
    for item in plan:
        calls: list[ToolCall] = []
        for raw in item.get("tool_calls", []):
            counter += 1
            calls.append(
                ToolCall(
                    id=raw.get("id", f"call_{counter}"),
                    name=raw["name"],
                    arguments=raw.get("arguments", {}),
                )
            )
        steps.append(ScriptedStep(tool_calls=tuple(calls), final=item.get("final")))
    return steps

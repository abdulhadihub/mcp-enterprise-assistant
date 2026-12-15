"""Live LLM provider for any OpenAI-compatible chat-completions endpoint.

Works with OpenAI, Azure OpenAI (with a compatible base URL) and local servers
such as Ollama or vLLM. Installed behind the optional ``live`` extra.
"""

from __future__ import annotations

import json
from typing import Any

from .config import Settings
from .models import LLMResponse, Message, ToolCall, ToolSpec


def _to_openai_message(message: Message) -> dict[str, Any]:
    if message.role == "assistant":
        payload: dict[str, Any] = {"role": "assistant", "content": message.content or ""}
        if message.tool_calls:
            payload["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {
                        "name": call.name,
                        "arguments": json.dumps(call.arguments),
                    },
                }
                for call in message.tool_calls
            ]
        return payload
    if message.role == "tool":
        return {
            "role": "tool",
            "tool_call_id": message.tool_call_id,
            "content": message.content or "",
        }
    return {"role": message.role, "content": message.content or ""}


def _to_openai_tool(tool: ToolSpec) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description,
            "parameters": tool.parameters,
        },
    }


def _parse_arguments(raw: str | None) -> dict[str, Any]:
    try:
        parsed = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return {"__parse_error__": raw}
    return parsed if isinstance(parsed, dict) else {"value": parsed}


class OpenAICompatibleProvider:
    def __init__(self, settings: Settings) -> None:
        try:
            from openai import AsyncOpenAI
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise RuntimeError(
                "Live runs need the 'live' extra: pip install -e '.[live]'"
            ) from exc

        if not settings.openai_api_key and not settings.openai_base_url:
            raise RuntimeError(
                "Live runs need OPENAI_API_KEY (or an OpenAI-compatible "
                "OPENAI_BASE_URL, e.g. a local Ollama/vLLM server)."
            )

        kwargs: dict[str, Any] = {}
        if settings.openai_api_key:
            kwargs["api_key"] = settings.openai_api_key
        else:
            kwargs["api_key"] = "not-needed"
        if settings.openai_base_url:
            kwargs["base_url"] = settings.openai_base_url
        self._client = AsyncOpenAI(**kwargs)
        self.model = settings.model

    async def complete(
        self, messages: list[Message], tools: list[ToolSpec]
    ) -> LLMResponse:
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": [_to_openai_message(m) for m in messages],
            "temperature": 0,
        }
        if tools:
            kwargs["tools"] = [_to_openai_tool(t) for t in tools]
            kwargs["tool_choice"] = "auto"

        response = await self._client.chat.completions.create(**kwargs)
        choice = response.choices[0].message
        tool_calls = [
            ToolCall(
                id=call.id,
                name=call.function.name,
                arguments=_parse_arguments(call.function.arguments),
            )
            for call in (choice.tool_calls or [])
        ]
        usage = response.usage
        return LLMResponse(
            content=choice.content,
            tool_calls=tool_calls,
            model=getattr(response, "model", self.model),
            prompt_tokens=usage.prompt_tokens if usage else 0,
            completion_tokens=usage.completion_tokens if usage else 0,
            usage_source="provider",
        )

"""OpenAI compatible model provider."""

from __future__ import annotations

import json
from typing import Any

from .config import Settings
from .llm import (
    LLMError,
    LLMNotConfigured,
    LLMProvider,
    LLMTimeout,
    estimate_completion_tokens,
    estimate_prompt_tokens,
)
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


def _parse_arguments(raw: str | None) -> tuple[dict[str, Any], str | None]:
    try:
        parsed = json.loads(raw or "{}")
    except json.JSONDecodeError as exc:
        return {}, f"arguments are not valid JSON: {exc.msg}"
    if not isinstance(parsed, dict):
        return {}, "arguments must be a JSON object"
    return parsed, None


def _retry_after(exc: Exception) -> float | None:
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if headers is None:
        return None
    value = headers.get("retry-after")
    if value is None:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        return None


class OpenAICompatibleProvider:
    provider_name = "openai_compatible"

    def __init__(self, settings: Settings) -> None:
        try:
            import openai
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise LLMNotConfigured(
                "live runs need the 'live' extra: pip install -e '.[live]'"
            ) from exc
        self._openai = openai
        if not settings.openai_api_key and not settings.openai_base_url:
            raise LLMNotConfigured(
                "live runs need OPENAI_API_KEY or an OpenAI-compatible "
                "OPENAI_BASE_URL (for example a local vLLM/Ollama server)"
            )
        self._client = openai.AsyncOpenAI(
            api_key=settings.openai_api_key or "not-needed",
            base_url=settings.openai_base_url,
            timeout=settings.llm_timeout_seconds,
            max_retries=0,
        )
        self.model = settings.model
        self.provider_name = (
            "deepseek" if settings.llm_provider == "deepseek" else "openai_compatible"
        )
        self._settings = settings

    async def complete(
        self, messages: list[Message], tools: list[ToolSpec]
    ) -> LLMResponse:
        openai = self._openai
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": [_to_openai_message(m) for m in messages],
            "temperature": self._settings.llm_temperature,
        }
        if self._settings.llm_max_output_tokens is not None:
            kwargs["max_tokens"] = self._settings.llm_max_output_tokens
        if tools:
            kwargs["tools"] = [_to_openai_tool(t) for t in tools]
            kwargs["tool_choice"] = "auto"

        try:
            response = await self._client.chat.completions.create(**kwargs)
        except openai.APITimeoutError as exc:
            raise LLMTimeout(f"provider timed out: {exc}") from exc
        except openai.RateLimitError as exc:
            raise LLMError(
                "provider rate limit",
                retryable=True,
                retry_after=_retry_after(exc),
                status_code=429,
            ) from exc
        except openai.APIConnectionError as exc:
            raise LLMError(
                "provider connection failed", retryable=True
            ) from exc
        except openai.APIStatusError as exc:
            raise LLMError(
                f"provider returned HTTP {exc.status_code}",
                retryable=exc.status_code >= 500 or exc.status_code == 429,
                retry_after=_retry_after(exc),
                status_code=exc.status_code,
            ) from exc
        except openai.OpenAIError as exc:
            raise LLMError(f"provider error: {type(exc).__name__}") from exc

        if not response.choices:
            raise LLMError("provider returned no choices", retryable=False)
        choice = response.choices[0].message
        tool_calls: list[ToolCall] = []
        for index, call in enumerate(choice.tool_calls or []):
            function = getattr(call, "function", None)
            name = getattr(function, "name", None) if function else None
            raw_arguments = getattr(function, "arguments", None) if function else None
            arguments, parse_error = _parse_arguments(raw_arguments)
            if not isinstance(name, str) or not name:
                name = f"__invalid_tool_{index}"
                parse_error = parse_error or "tool call has no function name"
            tool_calls.append(
                ToolCall(
                    id=getattr(call, "id", None) or f"call_{index}",
                    name=name,
                    arguments=arguments,
                    parse_error=parse_error,
                )
            )

        usage = response.usage
        if usage is not None and (
            getattr(usage, "prompt_tokens", None) is not None
            and getattr(usage, "completion_tokens", None) is not None
        ):
            prompt_tokens = int(usage.prompt_tokens)
            completion_tokens = int(usage.completion_tokens)
            usage_source = "provider"
        else:
            prompt_tokens = estimate_prompt_tokens(messages, tools)
            completion_tokens = estimate_completion_tokens(
                choice.content, tool_calls
            )
            usage_source = "estimated"

        return LLMResponse(
            content=choice.content,
            tool_calls=tool_calls,
            model=getattr(response, "model", None) or self.model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            usage_source=usage_source,
        )


def build_provider(settings: Settings) -> LLMProvider:
    if settings.llm_provider in {"openai", "deepseek"}:
        return OpenAICompatibleProvider(settings)
    raise LLMNotConfigured(
        f"unknown or unsupported LLM provider: {settings.llm_provider!r}"
    )

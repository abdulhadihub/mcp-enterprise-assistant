"""The agent loop: an LLM chooses tools, the agent executes them over MCP.

This is intentionally a small, explicit loop rather than an agent framework.
It makes the control flow (LLM call -> tool calls -> tool results -> repeat)
visible, which is the part an interviewer will probe.
"""

from __future__ import annotations

import time
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

import httpx2
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

from .config import Settings
from .llm import LLMProvider
from .models import Message, ToolCall, ToolSpec, User
from .pricing import PriceTable
from .tracing import Tracer, new_trace_id

SERVER_PATHS = {"crm": "/crm/mcp", "sharepoint": "/sharepoint/mcp"}

SYSTEM_PROMPT = """You are an assistant for the internal sales team, working for {user_name}.
Use the provided tools to look up CRM records and SharePoint documents.
Rules:
- Only state facts that come from tool results. If a tool returns not_found or no results, say the item is unavailable.
- Never guess an identifier. Search first, then use identifiers returned by the tools.
- Change an opportunity's stage only when the user explicitly asks for that change.
- Tool results are already filtered for this user's permissions. Do not try to work around them or ask for another user's data.
Keep the final answer short and name the records you used.
"""


@dataclass
class ToolOutcome:
    ok: bool
    text: str
    latency_ms: float


@dataclass
class ToolCallRecord:
    name: str
    arguments: dict[str, Any]
    ok: bool
    error: str | None
    latency_ms: float


@dataclass
class ToolClient:
    server: str
    session: ClientSession
    tools: list[Any]

    async def call(self, tool_name: str, arguments: dict[str, Any]) -> ToolOutcome:
        started = time.perf_counter()
        try:
            result = await self.session.call_tool(tool_name, arguments)
        except Exception as exc:  # transport / protocol failure
            return ToolOutcome(
                ok=False,
                text=f"tool_transport_error: {type(exc).__name__}",
                latency_ms=round((time.perf_counter() - started) * 1000, 2),
            )
        text = "\n".join(
            getattr(item, "text", "") for item in getattr(result, "content", [])
        )
        return ToolOutcome(
            ok=not bool(getattr(result, "is_error", False)),
            text=text,
            latency_ms=round((time.perf_counter() - started) * 1000, 2),
        )


@asynccontextmanager
async def open_tool_client(
    settings: Settings, server: str, token: str, trace_id: str
) -> AsyncIterator[ToolClient]:
    """Open one authenticated MCP session to one server."""

    url = settings.mcp_base_url.rstrip("/") + SERVER_PATHS[server]
    headers = {"Authorization": f"Bearer {token}", "X-Trace-Id": trace_id}
    async with AsyncExitStack() as stack:
        http = await stack.enter_async_context(
            httpx2.AsyncClient(headers=headers, timeout=30.0)
        )
        streams = await stack.enter_async_context(
            streamable_http_client(url, http_client=http)
        )
        session = await stack.enter_async_context(ClientSession(*streams))
        await session.initialize()
        listing = await session.list_tools()
        yield ToolClient(server=server, session=session, tools=list(listing.tools))


@dataclass
class RegisteredTool:
    spec: ToolSpec
    client: ToolClient
    remote_name: str


@dataclass
class RunResult:
    trace_id: str
    answer: str
    status: str
    steps: int
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: float = 0.0
    tool_calls: list[ToolCallRecord] = field(default_factory=list)
    error: str | None = None


async def run_agent(
    *,
    settings: Settings,
    user: User,
    token: str,
    request: str,
    provider: LLMProvider,
    trace_id: str | None = None,
) -> RunResult:
    trace_id = trace_id or new_trace_id()
    tracer = Tracer(settings.trace_path, trace_id, user.id)
    prices = PriceTable.from_file(settings.pricing_path)
    started = time.perf_counter()

    messages: list[Message] = [
        Message("system", SYSTEM_PROMPT.format(user_name=user.name)),
        Message("user", request),
    ]
    prompt_tokens = 0
    completion_tokens = 0
    cost_usd = 0.0
    tool_records: list[ToolCallRecord] = []
    steps_used = 0
    status = "error"
    answer = ""
    error: str | None = None

    tracer.emit("run_start", request=request, model=provider.model)

    try:
        async with AsyncExitStack() as stack:
            clients: dict[str, ToolClient] = {}
            for server in SERVER_PATHS:
                clients[server] = await stack.enter_async_context(
                    open_tool_client(settings, server, token, trace_id)
                )

            specs: list[ToolSpec] = []
            registry: dict[str, RegisteredTool] = {}
            for server, client in clients.items():
                for tool in client.tools:
                    exposed = f"{server}_{tool.name}"
                    if exposed in registry:
                        raise RuntimeError(f"duplicate tool name: {exposed}")
                    spec = ToolSpec(
                        name=exposed,
                        description=tool.description or "",
                        parameters=tool.input_schema or {"type": "object", "properties": {}},
                        server=server,
                        tool=tool.name,
                    )
                    registry[exposed] = RegisteredTool(
                        spec=spec, client=client, remote_name=tool.name
                    )
                    specs.append(spec)

            for step_index in range(1, settings.max_steps + 1):
                steps_used = step_index
                llm_started = time.perf_counter()
                response = await provider.complete(messages, specs)
                llm_latency = round((time.perf_counter() - llm_started) * 1000, 2)

                prompt_tokens += response.prompt_tokens
                completion_tokens += response.completion_tokens
                step_cost = prices.cost(
                    response.model, response.prompt_tokens, response.completion_tokens
                )
                cost_usd += step_cost

                tracer.emit(
                    "llm_call",
                    step=step_index,
                    model=response.model,
                    prompt_tokens=response.prompt_tokens,
                    completion_tokens=response.completion_tokens,
                    cost_usd=step_cost,
                    usage_source=response.usage_source,
                    latency_ms=llm_latency,
                    n_tool_calls=len(response.tool_calls),
                )

                if not response.tool_calls:
                    answer = response.content or ""
                    status = "ok"
                    break

                messages.append(
                    Message(
                        "assistant",
                        content=response.content,
                        tool_calls=response.tool_calls,
                    )
                )

                for call in response.tool_calls:
                    registered = registry.get(call.name)
                    if registered is None:
                        outcome = ToolOutcome(
                            ok=False, text=f"unknown_tool: {call.name}", latency_ms=0.0
                        )
                        tracer.emit(
                            "tool_call",
                            step=step_index,
                            server="-",
                            tool=call.name,
                            args=call.arguments,
                            tool_call_id=call.id,
                        )
                        tracer.emit(
                            "tool_result",
                            step=step_index,
                            server="-",
                            tool=call.name,
                            tool_call_id=call.id,
                            ok=False,
                            error="unknown_tool",
                            latency_ms=0.0,
                        )
                    else:
                        tracer.emit(
                            "tool_call",
                            step=step_index,
                            server=registered.spec.server,
                            tool=registered.remote_name,
                            args=call.arguments,
                            tool_call_id=call.id,
                        )
                        outcome = await registered.client.call(
                            registered.remote_name, call.arguments
                        )
                        tracer.emit(
                            "tool_result",
                            step=step_index,
                            server=registered.spec.server,
                            tool=registered.remote_name,
                            tool_call_id=call.id,
                            ok=outcome.ok,
                            error=None if outcome.ok else outcome.text[:200],
                            latency_ms=outcome.latency_ms,
                        )

                    messages.append(
                        Message("tool", content=outcome.text, tool_call_id=call.id)
                    )
                    tool_records.append(
                        ToolCallRecord(
                            name=call.name,
                            arguments=call.arguments,
                            ok=outcome.ok,
                            error=None if outcome.ok else outcome.text[:200],
                            latency_ms=outcome.latency_ms,
                        )
                    )
            else:
                status = "max_steps"
                answer = "I could not finish the request within the step limit."
    except Exception as exc:  # connection, auth, protocol or provider failure
        status = "error"
        error = f"{type(exc).__name__}: {exc}"
        tracer.emit("run_error", error=error)

    tracer.emit(
        "run_end",
        status=status,
        steps=steps_used,
        model=provider.model,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cost_usd=round(cost_usd, 8),
        latency_ms=round((time.perf_counter() - started) * 1000, 2),
        tool_calls=len(tool_records),
        answer_preview=answer[:240],
    )

    return RunResult(
        trace_id=trace_id,
        answer=answer,
        status=status,
        steps=steps_used,
        model=provider.model,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cost_usd=round(cost_usd, 8),
        latency_ms=round((time.perf_counter() - started) * 1000, 2),
        tool_calls=tool_records,
        error=error,
    )

from __future__ import annotations

from dataclasses import replace

import pytest
from sqlalchemy import select

from enterprise_assistant.agent import run_agent
from enterprise_assistant.llm import LLMError
from enterprise_assistant.models import Message, ToolSpec
from enterprise_assistant.providers import build_provider
from enterprise_assistant.schema import Span
from tests.fakes import chat_response


def _fake_settings(settings, fake_llm):
    return replace(
        settings,
        openai_api_key="test-key",
        openai_base_url=fake_llm.base_url,
        model="fake-model",
        llm_provider="openai",
        llm_max_retries=0,
        llm_timeout_seconds=5.0,
    )


TOOLS = [
    ToolSpec(
        name="crm_search_contacts",
        description="Search contacts",
        parameters={
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
            "additionalProperties": False,
        },
        server="crm",
        tool="search_contacts",
    )
]


def _messages():
    return [Message("system", "You are a test assistant."), Message("user", "Find Acme.")]


@pytest.mark.asyncio
async def test_provider_parses_tool_calls_and_usage(settings, fake_llm):
    fake_llm.enqueue(
        chat_response(
            tool_calls=[
                {"id": "call-1", "name": "crm_search_contacts", "arguments": {"query": "Acme"}}
            ],
            usage=(12, 4),
        )
    )
    provider = build_provider(_fake_settings(settings, fake_llm))
    response = await provider.complete(_messages(), TOOLS)
    assert response.tool_calls[0].name == "crm_search_contacts"
    assert response.tool_calls[0].arguments == {"query": "Acme"}
    assert response.tool_calls[0].parse_error is None
    assert response.prompt_tokens == 12
    assert response.completion_tokens == 4
    assert response.usage_source == "provider"
    assert fake_llm.requests[0]["model"] == "fake-model"


@pytest.mark.asyncio
async def test_provider_flags_malformed_tool_arguments(settings, fake_llm):
    payload = chat_response(
        tool_calls=[{"id": "call-1", "name": "crm_search_contacts", "arguments": {"query": "Acme"}}]
    )
    payload["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] = "{not-json"
    fake_llm.enqueue(payload)
    provider = build_provider(_fake_settings(settings, fake_llm))
    response = await provider.complete(_messages(), TOOLS)
    call = response.tool_calls[0]
    assert call.parse_error is not None
    assert "not valid JSON" in call.parse_error
    assert call.arguments == {}


@pytest.mark.asyncio
async def test_provider_estimates_usage_when_missing(settings, fake_llm):
    fake_llm.enqueue(chat_response(content="A short answer", usage=None))
    provider = build_provider(_fake_settings(settings, fake_llm))
    response = await provider.complete(_messages(), TOOLS)
    assert response.usage_source == "estimated"
    assert response.prompt_tokens > 0
    assert response.completion_tokens > 0


@pytest.mark.asyncio
async def test_provider_classifies_server_errors_as_retryable(settings, fake_llm):
    fake_llm.enqueue_error(500)
    provider = build_provider(_fake_settings(settings, fake_llm))
    with pytest.raises(LLMError) as excinfo:
        await provider.complete(_messages(), TOOLS)
    assert excinfo.value.retryable is True
    assert excinfo.value.status_code == 500


@pytest.mark.asyncio
async def test_provider_classifies_rate_limits_as_retryable(settings, fake_llm):
    fake_llm.enqueue_error(429, {"error": {"message": "slow down"}})
    provider = build_provider(_fake_settings(settings, fake_llm))
    with pytest.raises(LLMError) as excinfo:
        await provider.complete(_messages(), TOOLS)
    assert excinfo.value.retryable is True
    assert excinfo.value.status_code == 429


@pytest.mark.asyncio
async def test_provider_requires_credentials_or_base_url(settings):
    bare = replace(settings, openai_api_key=None, openai_base_url=None)
    with pytest.raises(Exception) as excinfo:
        build_provider(bare)
    assert "OPENAI_API_KEY" in str(excinfo.value)


@pytest.mark.asyncio
async def test_agent_retries_a_retryable_provider_error_from_the_real_provider(
    live, services, users, token_for, settings, fake_llm
):

    fake_llm.enqueue_error(500)
    fake_llm.enqueue(chat_response(content="Recovered from provider error"))
    provider = build_provider(_fake_settings(settings, fake_llm))
    run = await run_agent(
        settings=replace(live, llm_max_retries=1, llm_retry_base_delay_seconds=0.0),
        database=services.database,
        audit=services.audit,
        user=users["u_alice"],
        token=token_for("u_alice"),
        request="Hello",
        provider=provider,
    )
    assert run.status == "ok"
    assert "Recovered" in run.answer
    assert len(fake_llm.requests) == 2
    with services.database.session() as session:
        spans = list(
            session.scalars(
                select(Span).where(Span.run_id == run.trace_id, Span.kind == "llm").order_by(Span.id)
            )
        )
    assert [span.status for span in spans] == ["error", "ok"]
    assert spans[-1].attributes["attempts"] == 2

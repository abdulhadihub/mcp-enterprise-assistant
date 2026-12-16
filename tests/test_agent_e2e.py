from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest
from sqlalchemy import select

from enterprise_assistant.agent import AgentInputError, run_agent
from enterprise_assistant.config import REPO_ROOT
from enterprise_assistant.evaluation import load_cases
from enterprise_assistant.llm import (
    LLMError,
    LLMResponse,
    ScriptedProvider,
    ScriptedStep,
    steps_from_plan,
)
from enterprise_assistant.models import Message, ToolCall
from enterprise_assistant.schema import Approval, AuditRecord, FundingOpportunity, Run, Span


def _case(case_id: str) -> dict:
    path = REPO_ROOT / "eval" / "cases.jsonl"
    return next(case for case in load_cases(path) if case["id"] == case_id)


async def _run(live, services, users, token_for, case_id, *, provider=None, settings=None):
    case = _case(case_id)
    provider = provider or ScriptedProvider(steps_from_plan(case["plan"]))
    return await run_agent(
        settings=settings or live,
        database=services.database,
        audit=services.audit,
        user=users[case["user"]],
        token=token_for(case["user"]),
        request=case["request"],
        provider=provider,
    )


def _audit(services, trace_id):
    with services.database.session() as session:
        return list(
            session.scalars(
                select(AuditRecord)
                .where(AuditRecord.trace_id == trace_id)
                .order_by(AuditRecord.id)
            )
        )


@pytest.mark.asyncio
async def test_scripted_agent_runs_the_full_loop_over_mcp(live, services, users, token_for):
    run = await _run(live, services, users, token_for, "alice_acme_pipeline")
    assert run.status == "ok"
    assert [record.name for record in run.tool_calls] == [
        "crm_search_contacts",
        "crm_list_funding_opportunities",
        "sharepoint_search_documents",
        "sharepoint_get_document",
    ]
    assert all(record.ok for record in run.tool_calls)
    assert "two PhD students" in run.answer

    with services.database.session() as session:
        row = session.get(Run, run.trace_id)
        assert row is not None and row.status == "ok" and row.user_id == "u_alice"
        spans = list(session.scalars(select(Span).where(Span.run_id == run.trace_id)))
    kinds = {span.kind for span in spans}
    assert {"llm", "tool"} <= kinds
    assert any(span.kind == "tool" and span.status == "ok" for span in spans)
    allowed = [record for record in _audit(services, run.trace_id) if record.decision == "allowed"]
    assert len(allowed) >= 4


@pytest.mark.asyncio
async def test_denied_tool_is_audited_and_fed_back_to_the_model(live, services, users, token_for):
    run = await _run(live, services, users, token_for, "bob_direct_doc_denied")
    assert run.status == "ok"
    assert len(run.tool_calls) == 1
    assert run.tool_calls[0].ok is False
    assert "not_found" in (run.tool_calls[0].error or "")

    denied = [r for r in _audit(services, run.trace_id) if r.decision == "denied"]
    assert len(denied) == 1
    assert denied[0].tool == "sharepoint.get_document"
    assert denied[0].reason == "not_visible"


@pytest.mark.asyncio
async def test_agent_can_propose_but_not_apply_a_stage_change(live, services, users, token_for):
    run = await _run(live, services, users, token_for, "alice_propose_stage")
    assert run.status == "ok"
    assert run.tool_calls[-1].name == "crm_propose_funding_stage_change"
    assert run.tool_calls[-1].ok

    with services.database.session() as session:
        approvals = list(session.scalars(select(Approval).where(Approval.trace_id == run.trace_id)))
        assert len(approvals) == 1
        assert approvals[0].status == "pending"
        assert session.get(FundingOpportunity, "fo_2001").stage == "proposal"
    assert any(
        record.action == "approval_proposed" for record in _audit(services, run.trace_id)
    )


@pytest.mark.asyncio
async def test_unknown_and_invalid_tool_calls_are_rejected_before_mcp(live, services, users, token_for):
    provider = ScriptedProvider(
        [
            ScriptedStep(
                tool_calls=(
                    ToolCall(id="c1", name="crm_does_not_exist", arguments={}),
                    ToolCall(id="c2", name="crm_list_funding_opportunities", arguments={"limit": 0}),
                )
            ),
            ScriptedStep(final="I could not use those tools."),
        ]
    )
    run = await run_agent(
        settings=live,
        database=services.database,
        audit=services.audit,
        user=users["u_alice"],
        token=token_for("u_alice"),
        request="Try some tools.",
        provider=provider,
    )
    assert run.status == "ok"
    assert [record.ok for record in run.tool_calls] == [False, False]
    assert run.tool_calls[0].error and "unknown_tool" in run.tool_calls[0].error
    assert run.tool_calls[1].error and "invalid_arguments" in run.tool_calls[1].error
    denials = [r for r in _audit(services, run.trace_id) if r.decision == "denied"]
    reasons = {r.reason for r in denials}
    assert any(reason.startswith("unknown_tool: crm_does_not_exist") for reason in reasons)
    assert any(reason.startswith("invalid_arguments: limit") for reason in reasons)


@pytest.mark.asyncio
async def test_malformed_json_arguments_are_rejected_without_a_tool_call(live, services, users, token_for):
    provider = ScriptedProvider(
        [
            ScriptedStep(
                tool_calls=(
                    ToolCall(
                        id="c1",
                        name="crm_search_contacts",
                        arguments={},
                        parse_error="arguments are not valid JSON",
                    ),
                )
            ),
            ScriptedStep(final="Let me answer without that result."),
        ]
    )
    run = await run_agent(
        settings=live,
        database=services.database,
        audit=services.audit,
        user=users["u_alice"],
        token=token_for("u_alice"),
        request="Search for Acme.",
        provider=provider,
    )
    assert run.status == "ok"
    assert run.tool_calls[0].ok is False
    assert "invalid_arguments" in (run.tool_calls[0].error or "")
    assert any(r.reason.startswith("invalid_arguments") for r in _audit(services, run.trace_id))


@pytest.mark.asyncio
async def test_repeated_tool_calls_are_bounded(live, services, users, token_for):
    call = ToolCall(id="c1", name="crm_search_contacts", arguments={"query": "Acme"})
    provider = ScriptedProvider(
        [
            ScriptedStep(tool_calls=(call, call)),
            ScriptedStep(final="Acme has contacts."),
        ]
    )
    settings = replace(live, max_repeated_tool_calls=1)
    run = await run_agent(
        settings=settings,
        database=services.database,
        audit=services.audit,
        user=users["u_alice"],
        token=token_for("u_alice"),
        request="Search for Acme.",
        provider=provider,
    )
    assert run.status == "ok"
    assert [record.ok for record in run.tool_calls] == [True, False]
    assert "repeated_tool_call" in (run.tool_calls[1].error or "")
    assert any(r.reason == "repeated_tool_call" for r in _audit(services, run.trace_id))


@pytest.mark.asyncio
async def test_tool_call_budget_stops_the_run(live, services, users, token_for):
    provider = ScriptedProvider(
        [
            ScriptedStep(
                tool_calls=(
                    ToolCall(id="c1", name="crm_search_contacts", arguments={"query": "Acme"}),
                    ToolCall(id="c2", name="crm_list_funding_opportunities", arguments={}),
                )
            ),
        ]
    )
    settings = replace(live, max_total_tool_calls=1)
    run = await run_agent(
        settings=settings,
        database=services.database,
        audit=services.audit,
        user=users["u_alice"],
        token=token_for("u_alice"),
        request="Look at Acme.",
        provider=provider,
    )
    assert run.status == "budget_exceeded"
    assert [record.ok for record in run.tool_calls] == [True, False]
    assert "tool_call_budget_exceeded" in (run.tool_calls[1].error or "")
    with services.database.session() as session:
        assert session.get(Run, run.trace_id).status == "budget_exceeded"


@pytest.mark.asyncio
async def test_step_limit_stops_the_run(live, services, users, token_for):
    call = ToolCall(id="c1", name="crm_search_contacts", arguments={"query": "Acme"})
    provider = ScriptedProvider(
        [ScriptedStep(tool_calls=(call,)), ScriptedStep(tool_calls=(call,))]
    )
    settings = replace(live, max_steps=2, max_repeated_tool_calls=0)
    run = await run_agent(
        settings=settings,
        database=services.database,
        audit=services.audit,
        user=users["u_alice"],
        token=token_for("u_alice"),
        request="Search twice.",
        provider=provider,
    )
    assert run.status == "max_steps"
    assert run.steps == 2


class _FlakyProvider:
    model = "flaky"
    provider_name = "fake"

    def __init__(self) -> None:
        self.calls = 0

    async def complete(self, messages, tools):
        self.calls += 1
        if self.calls == 1:
            raise LLMError("temporary outage", retryable=True)
        return LLMResponse(content="Recovered answer", model=self.model, prompt_tokens=10, completion_tokens=2)


@pytest.mark.asyncio
async def test_retryable_provider_error_is_retried(live, services, users, token_for):
    settings = replace(live, llm_max_retries=1, llm_retry_base_delay_seconds=0.0)
    provider = _FlakyProvider()
    run = await run_agent(
        settings=settings,
        database=services.database,
        audit=services.audit,
        user=users["u_alice"],
        token=token_for("u_alice"),
        request="Hello",
        provider=provider,
    )
    assert run.status == "ok"
    assert run.answer == "Recovered answer"
    assert provider.calls == 2
    with services.database.session() as session:
        spans = list(
            session.scalars(
                select(Span).where(Span.run_id == run.trace_id, Span.kind == "llm").order_by(Span.id)
            )
        )
    assert [span.status for span in spans] == ["error", "ok"]
    assert spans[1].attributes["attempts"] == 2


class _SlowProvider:
    model = "slow"

    async def complete(self, messages, tools):
        await asyncio.sleep(1)
        return LLMResponse(content="late", model="slow")


@pytest.mark.asyncio
async def test_provider_timeout_is_bounded_and_recorded(live, services, users, token_for):
    settings = replace(live, llm_timeout_seconds=0.05, llm_max_retries=0)
    run = await run_agent(
        settings=settings,
        database=services.database,
        audit=services.audit,
        user=users["u_alice"],
        token=token_for("u_alice"),
        request="Hello",
        provider=_SlowProvider(),
    )
    assert run.status == "error"
    assert "timed out" in (run.error or "")
    with services.database.session() as session:
        assert session.get(Run, run.trace_id).status == "error"


class _RecordingProvider:
    model = "recording"

    def __init__(self) -> None:
        self.messages: list[Message] = []

    async def complete(self, messages, tools):
        self.messages = list(messages)
        return LLMResponse(content="History used", model=self.model)


@pytest.mark.asyncio
async def test_conversation_history_is_passed_to_the_provider(live, services, users, token_for):
    provider = _RecordingProvider()
    run = await run_agent(
        settings=live,
        database=services.database,
        audit=services.audit,
        user=users["u_alice"],
        token=token_for("u_alice"),
        request="What about the other organisation?",
        provider=provider,
        history=[
            Message("user", "Show me Acme."),
            Message("assistant", "Acme has two active funding opportunities."),
        ],
    )
    assert run.status == "ok"
    assert [m.role for m in provider.messages] == ["system", "user", "assistant", "user"]
    assert provider.messages[1].content == "Show me Acme."
    assert provider.messages[3].content == "What about the other organisation?"


@pytest.mark.asyncio
async def test_empty_or_oversized_request_is_rejected_before_any_run(live, services, users, token_for):
    provider = ScriptedProvider([ScriptedStep(final="unused")])
    with pytest.raises(AgentInputError):
        await run_agent(
            settings=live,
            database=services.database,
            audit=services.audit,
            user=users["u_alice"],
            token=token_for("u_alice"),
            request="   ",
            provider=provider,
        )
    with pytest.raises(AgentInputError):
        await run_agent(
            settings=replace(live, max_message_chars=10),
            database=services.database,
            audit=services.audit,
            user=users["u_alice"],
            token=token_for("u_alice"),
            request="a" * 11,
            provider=provider,
        )


@pytest.mark.asyncio
async def test_overall_run_deadline_bounds_a_slow_provider(live, services, users, token_for):
    settings = replace(
        live,
        run_timeout_seconds=0.05,
        llm_timeout_seconds=5.0,
        llm_max_retries=3,
        llm_retry_base_delay_seconds=0.0,
    )
    run = await run_agent(
        settings=settings,
        database=services.database,
        audit=services.audit,
        user=users["u_alice"],
        token=token_for("u_alice"),
        request="Hello",
        provider=_SlowProvider(),
    )
    assert run.latency_ms < 2000
    assert run.status in {"error", "timeout"}

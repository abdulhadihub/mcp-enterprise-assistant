from __future__ import annotations

import json

import pytest

from enterprise_assistant.agent import run_agent
from enterprise_assistant.config import load_settings
from enterprise_assistant.evaluation import load_cases
from enterprise_assistant.llm import ScriptedProvider, steps_from_plan


def _case(case_id: str) -> dict:
    path = load_settings().repo_root / "eval" / "cases.jsonl"
    return next(case for case in load_cases(path) if case["id"] == case_id)


@pytest.mark.asyncio
async def test_scripted_agent_runs_the_full_loop_over_mcp(live, users, token_for):
    case = _case("alice_acme_pipeline")
    run = await run_agent(
        settings=live,
        user=users["u_alice"],
        token=token_for("u_alice"),
        request=case["request"],
        provider=ScriptedProvider(steps_from_plan(case["plan"])),
    )

    assert run.status == "ok"
    assert [record.name for record in run.tool_calls] == case["expected_tools"]
    assert all(record.ok for record in run.tool_calls)
    assert "120 seats" in run.answer

    events = [
        json.loads(line)
        for line in live.trace_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    names = [event["event"] for event in events if event["trace_id"] == run.trace_id]
    for expected in ("run_start", "llm_call", "tool_call", "tool_result", "run_end"):
        assert expected in names


@pytest.mark.asyncio
async def test_denied_tool_is_audited_and_fed_back_to_the_model(live, users, token_for):
    case = _case("bob_direct_doc_denied")
    run = await run_agent(
        settings=live,
        user=users["u_bob"],
        token=token_for("u_bob"),
        request=case["request"],
        provider=ScriptedProvider(steps_from_plan(case["plan"])),
    )

    assert run.status == "ok"
    assert len(run.tool_calls) == 1
    assert run.tool_calls[0].ok is False
    assert "not_found" in (run.tool_calls[0].error or "")

    audit = [
        json.loads(line)
        for line in live.audit_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    denied = [
        record
        for record in audit
        if record["trace_id"] == run.trace_id and record["decision"] == "denied"
    ]
    assert len(denied) == 1
    assert denied[0]["tool"] == "sharepoint.get_document"
    assert denied[0]["reason"] == "not_visible"

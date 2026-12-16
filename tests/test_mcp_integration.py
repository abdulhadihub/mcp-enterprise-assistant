from __future__ import annotations

import json

import pytest

from enterprise_assistant.agent import open_tool_client
from enterprise_assistant.crm import NotFound


@pytest.mark.asyncio
async def test_crm_tools_filter_by_user(live, token_for):
    async with open_tool_client(live, "crm", token_for("u_alice"), "trace-alice") as client:
        outcome = await client.call("search_contacts", {"query": "Acme"})
    assert outcome.ok
    payload = json.loads(outcome.text)
    assert {c["id"] for c in payload["contacts"]} == {"ct_1001", "ct_1002"}
    assert payload["total"] == 2

    async with open_tool_client(live, "crm", token_for("u_bob"), "trace-bob") as client:
        outcome = await client.call("search_contacts", {"query": "Acme"})
    assert outcome.ok
    assert json.loads(outcome.text)["contacts"] == []


@pytest.mark.asyncio
async def test_tool_schemas_validate_inputs(live, token_for):
    async with open_tool_client(live, "crm", token_for("u_alice"), "trace-alice") as client:
        outcome = await client.call("search_contacts", {"query": "Acme", "limit": 0})
        too_long = await client.call("search_contacts", {"query": "x" * 201})
    assert not outcome.ok
    assert not too_long.ok


@pytest.mark.asyncio
async def test_hidden_record_is_reported_as_not_found(live, token_for):
    async with open_tool_client(live, "crm", token_for("u_bob"), "trace-bob") as client:
        outcome = await client.call("get_contact", {"contact_id": "ct_1001"})
    assert not outcome.ok
    assert "not_found" in outcome.text

    async with open_tool_client(live, "sharepoint", token_for("u_bob"), "trace-bob") as client:
        outcome = await client.call("get_document", {"document_id": "doc_3002"})
    assert not outcome.ok
    assert "not_found" in outcome.text


@pytest.mark.asyncio
async def test_document_is_visible_to_the_right_user(live, token_for):
    async with open_tool_client(live, "sharepoint", token_for("u_alice"), "trace-alice") as client:
        outcome = await client.call("get_document", {"document_id": "doc_3002"})
    assert outcome.ok
    assert "data residency" in json.loads(outcome.text)["content"]


@pytest.mark.asyncio
async def test_crm_write_is_propose_only_and_needs_confirmation(live, services, users, token_for):
    async with open_tool_client(live, "crm", token_for("u_alice"), "trace-alice") as client:
        names = {tool.name for tool in client.tools}
        assert names == {
            "search_contacts",
            "get_contact",
            "list_funding_opportunities",
            "propose_funding_stage_change",
        }

        outcome = await client.call(
            "propose_funding_stage_change",
            {"funding_opportunity_id": "fo_2001", "proposed_stage": "submitted", "reason": "test"},
        )
        assert outcome.ok
        approval = json.loads(outcome.text)
        assert approval["status"] == "pending"

    with services.database.session() as session:
        from enterprise_assistant.schema import FundingOpportunity

        assert session.get(FundingOpportunity, "fo_2001").stage == "proposal"

    executed = services.approvals.approve(users["u_alice"], approval["id"])
    assert executed["status"] == "executed"
    with services.database.session() as session:
        from enterprise_assistant.schema import FundingOpportunity

        assert session.get(FundingOpportunity, "fo_2001").stage == "submitted"


@pytest.mark.asyncio
async def test_non_owner_proposal_is_not_visible(live, token_for):
    async with open_tool_client(live, "crm", token_for("u_bob"), "trace-bob") as client:
        outcome = await client.call(
            "propose_funding_stage_change",
            {"funding_opportunity_id": "fo_2001", "proposed_stage": "submitted"},
        )
    assert not outcome.ok
    assert "not_found" in outcome.text


@pytest.mark.asyncio
async def test_pagination_fields_are_returned(live, token_for):
    async with open_tool_client(live, "sharepoint", token_for("u_alice"), "trace-alice") as client:
        outcome = await client.call("search_documents", {"query": "Acme", "limit": 1, "offset": 1})
    assert outcome.ok
    payload = json.loads(outcome.text)
    assert payload["total"] == 3
    assert len(payload["documents"]) == 1
    assert payload["limit"] == 1 and payload["offset"] == 1


@pytest.mark.asyncio
async def test_unknown_document_raises_not_found(services, users):
    with pytest.raises(NotFound):
        services.sharepoint.get_document(users["u_alice"], "doc_missing")


@pytest.mark.asyncio
async def test_tool_rate_limit_denies_excess_calls(server_factory, token_for):
    with server_factory(tool_rate_limit_per_minute=1) as server:
        async with open_tool_client(server, "crm", token_for("u_alice"), "trace-rate") as client:
            first = await client.call("search_contacts", {"query": "Acme"})
            second = await client.call("search_contacts", {"query": "Acme"})
    assert first.ok
    assert not second.ok
    assert "rate_limited" in second.text


@pytest.mark.asyncio
async def test_protocol_level_validation_errors_are_audited(live, services, token_for):
    from sqlalchemy import select

    from enterprise_assistant.schema import AuditRecord

    async with open_tool_client(live, "crm", token_for("u_alice"), "trace-protocol") as client:
        bad = await client.call("search_contacts", {"query": "Acme", "limit": 0})
        unknown = await client.call("does_not_exist", {})
    assert not bad.ok
    assert not unknown.ok
    with services.database.session() as session:
        rows = list(
            session.scalars(
                select(AuditRecord).where(AuditRecord.trace_id == "trace-protocol")
            )
        )
    reasons = {row.reason for row in rows}
    assert "invalid_arguments" in reasons
    assert "unknown_tool" in reasons
    assert rows and all(row.decision == "denied" for row in rows)

from __future__ import annotations

import json

import pytest

from enterprise_assistant.agent import open_tool_client


@pytest.mark.asyncio
async def test_crm_tools_filter_by_user(live, token_for):
    async with open_tool_client(live, "crm", token_for("u_alice"), "trace-alice") as client:
        outcome = await client.call("search_contacts", {"query": "Acme"})
    assert outcome.ok
    assert {c["id"] for c in json.loads(outcome.text)["contacts"]} == {
        "ct_1001",
        "ct_1002",
    }

    async with open_tool_client(live, "crm", token_for("u_bob"), "trace-bob") as client:
        outcome = await client.call("search_contacts", {"query": "Acme"})
    assert outcome.ok
    assert json.loads(outcome.text)["contacts"] == []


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
async def test_write_is_denied_for_a_non_owner_and_allowed_for_the_owner(live, token_for):
    async with open_tool_client(live, "crm", token_for("u_bob"), "trace-bob") as client:
        outcome = await client.call(
            "update_opportunity_stage",
            {"opportunity_id": "op_2001", "stage": "negotiation"},
        )
    assert not outcome.ok
    assert "not_found" in outcome.text

    async with open_tool_client(live, "crm", token_for("u_alice"), "trace-alice") as client:
        outcome = await client.call(
            "update_opportunity_stage",
            {"opportunity_id": "op_2001", "stage": "negotiation"},
        )
    assert outcome.ok
    assert json.loads(outcome.text)["stage"] == "negotiation"

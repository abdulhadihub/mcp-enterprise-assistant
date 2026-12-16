from __future__ import annotations

import httpx

from tests.fakes import chat_response

FAKE = dict(
    openai_api_key="test-key",
    model="fake-model",
    llm_provider="openai",
)


def _fake_overrides(fake_llm, **extra):
    return {**FAKE, "openai_base_url": fake_llm.base_url, **extra}


def _headers(token):
    return {"Authorization": f"Bearer {token}"}


def test_chat_persists_conversation_run_trace_and_metrics(server_factory, fake_llm, token_for, services):
    fake_llm.enqueue(chat_response(content="Acme has two active funding opportunities."))
    with server_factory(**_fake_overrides(fake_llm)) as server:
        with httpx.Client(base_url=server.mcp_base_url, timeout=30) as client:
            alice = _headers(token_for("u_alice"))
            bob = _headers(token_for("u_bob"))
            response = client.post(
                "/api/v1/chat",
                headers=alice,
                json={"message": "Which Acme funding opportunities are active?"},
            )
            assert response.status_code == 200, response.text
            body = response.json()
            conversation_id = body["conversation_id"]
            trace_id = body["run"]["trace_id"]
            assert body["run"]["status"] == "ok"
            assert "two active funding opportunities" in body["run"]["answer"]
            assert body["pending_approvals"] == []

            conversations = client.get("/api/v1/conversations", headers=alice)
            assert conversations.status_code == 200
            assert conversations.json()[0]["id"] == conversation_id
            assert conversations.json()[0]["message_count"] == 2

            detail = client.get(f"/api/v1/conversations/{conversation_id}", headers=alice)
            assert detail.status_code == 200
            assert [m["role"] for m in detail.json()["messages"]] == ["user", "assistant"]

            # Another user cannot read the conversation, its run or its trace.
            assert client.get(f"/api/v1/conversations/{conversation_id}", headers=bob).status_code == 404
            assert client.get(f"/api/v1/runs/{trace_id}", headers=bob).status_code == 404

            runs = client.get("/api/v1/runs", headers=alice)
            assert runs.status_code == 200 and runs.json()[0]["trace_id"] == trace_id
            run_detail = client.get(f"/api/v1/runs/{trace_id}", headers=alice)
            assert run_detail.status_code == 200
            assert any(span["kind"] == "llm" for span in run_detail.json()["spans"])

            metrics = client.get("/metrics")
            assert metrics.status_code == 200
            assert "assistant_runs_recorded 1" in metrics.text

    with services.database.session() as session:
        from sqlalchemy import select

        from enterprise_assistant.schema import AuditRecord

        actions = [row.action for row in session.scalars(select(AuditRecord))]
    assert "chat" in actions


def test_follow_up_uses_persisted_history(server_factory, fake_llm, token_for):
    fake_llm.enqueue(chat_response(content="First answer."))
    fake_llm.enqueue(chat_response(content="Second answer."))
    with server_factory(**_fake_overrides(fake_llm)) as server:
        with httpx.Client(base_url=server.mcp_base_url, timeout=30) as client:
            alice = _headers(token_for("u_alice"))
            first = client.post("/api/v1/chat", headers=alice, json={"message": "First question?"})
            assert first.status_code == 200, first.text
            conversation_id = first.json()["conversation_id"]
            second = client.post(
                "/api/v1/chat",
                headers=alice,
                json={"message": "Follow-up question?", "conversation_id": conversation_id},
            )
            assert second.status_code == 200, second.text
            assert second.json()["run"]["answer"] == "Second answer."
            assert second.json()["conversation_id"] == conversation_id

    second_request = fake_llm.requests[1]["messages"]
    roles = [message["role"] for message in second_request]
    assert roles == ["system", "user", "assistant", "user"]
    assert second_request[1]["content"] == "First question?"
    assert second_request[2]["content"] == "First answer."
    assert second_request[3]["content"] == "Follow-up question?"


def test_chat_proposes_a_change_that_only_the_user_can_confirm(
    server_factory, fake_llm, token_for, services
):
    fake_llm.enqueue(
        chat_response(
            tool_calls=[
                {
                    "id": "call-1",
                    "name": "crm_propose_funding_stage_change",
                    "arguments": {
                        "funding_opportunity_id": "fo_2001",
                        "proposed_stage": "submitted",
                        "reason": "User asked",
                    },
                }
            ]
        )
    )
    fake_llm.enqueue(chat_response(content="I prepared the change; please confirm it."))
    with server_factory(**_fake_overrides(fake_llm)) as server:
        with httpx.Client(base_url=server.mcp_base_url, timeout=30) as client:
            alice = _headers(token_for("u_alice"))
            bob = _headers(token_for("u_bob"))
            response = client.post(
                "/api/v1/chat",
                headers=alice,
                json={"message": "Move the Acme industry PhD 2027 to submitted."},
            )
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["run"]["status"] == "ok"
            assert len(body["pending_approvals"]) == 1
            approval_id = body["pending_approvals"][0]["id"]

            # The proposal did not change the funding stage.
            from enterprise_assistant.schema import FundingOpportunity

            with services.database.session() as session:
                assert session.get(FundingOpportunity, "fo_2001").stage == "proposal"

            pending = client.get("/api/v1/approvals?status=pending", headers=alice)
            assert pending.status_code == 200
            assert [item["id"] for item in pending.json()] == [approval_id]

            assert client.post(f"/api/v1/approvals/{approval_id}/approve", headers=bob).status_code == 404
            approved = client.post(f"/api/v1/approvals/{approval_id}/approve", headers=alice)
            assert approved.status_code == 200, approved.text
            assert approved.json()["status"] == "executed"

            replay = client.post(f"/api/v1/approvals/{approval_id}/approve", headers=alice)
            assert replay.status_code == 200
            assert replay.json()["idempotent"] is True

            with services.database.session() as session:
                assert session.get(FundingOpportunity, "fo_2001").stage == "submitted"


def test_chat_returns_503_when_no_model_is_configured(
    server_factory, token_for, settings
):
    with server_factory(
        openai_api_key=None,
        openai_base_url=None,
        llm_provider="openai",
    ) as server:
        with httpx.Client(base_url=server.mcp_base_url, timeout=30) as client:
            response = client.post(
                "/api/v1/chat",
                headers=_headers(token_for("u_alice")),
                json={"message": "Hello"},
            )
    assert response.status_code == 503
    assert "llm_not_configured" in response.json()["detail"]


def test_chat_rate_limit_is_enforced(server_factory, fake_llm, token_for):
    fake_llm.enqueue(chat_response(content="Only one request."))
    overrides = _fake_overrides(fake_llm, chat_rate_limit_per_minute=1)
    with server_factory(**overrides) as server:
        with httpx.Client(base_url=server.mcp_base_url, timeout=30) as client:
            alice = _headers(token_for("u_alice"))
            first = client.post("/api/v1/chat", headers=alice, json={"message": "One"})
            second = client.post("/api/v1/chat", headers=alice, json={"message": "Two"})
    assert first.status_code == 200
    assert second.status_code == 429
    assert second.json()["detail"] == "rate_limited"
    assert second.headers["retry-after"] == "60"
    assert len(fake_llm.requests) == 1


def test_non_admin_cannot_use_admin_endpoints(server_factory, token_for):
    with server_factory(**_fake_overrides_for_admin_tests()) as server:
        with httpx.Client(base_url=server.mcp_base_url, timeout=30) as client:
            forbidden = client.get("/api/v1/admin/users", headers=_headers(token_for("u_alice")))
    assert forbidden.status_code == 403


def _fake_overrides_for_admin_tests():
    # Admin endpoints do not need a model; still pass no provider config.
    return {"openai_api_key": None, "openai_base_url": None}


def test_admin_manages_users_groups_acl_and_audit(server_factory, token_for, services):
    with server_factory(openai_api_key=None, openai_base_url=None) as server:
        with httpx.Client(base_url=server.mcp_base_url, timeout=30) as client:
            admin = _headers(token_for("u_admin"))
            users = client.get("/api/v1/admin/users", headers=admin)
            assert users.status_code == 200
            assert "u_alice" in {item["id"] for item in users.json()}

            created = client.post(
                "/api/v1/admin/users",
                headers=admin,
                json={
                    "id": "u_new",
                    "name": "New Rep",
                    "email": "new@example.test",
                    "roles": ["researcher"],
                    "groups": ["research"],
                },
            )
            assert created.status_code == 201, created.text
            duplicate = client.post(
                "/api/v1/admin/users",
                headers=admin,
                json={"id": "u_new", "name": "Again"},
            )
            assert duplicate.status_code == 409

            group = client.post(
                "/api/v1/admin/groups",
                headers=admin,
                json={"id": "ops", "name": "Operations"},
            )
            assert group.status_code == 201
            added = client.post(
                "/api/v1/admin/groups/ops/members",
                headers=admin,
                json={"user_id": "u_new"},
            )
            assert added.status_code == 200 and added.json()["added"] is True
            removed = client.delete("/api/v1/admin/groups/ops/members/u_new", headers=admin)
            assert removed.status_code == 200 and removed.json()["removed"] is True

            grant = client.post(
                "/api/v1/admin/documents/doc_3006/acl",
                headers=admin,
                json={"principal": "user:u_new"},
            )
            assert grant.status_code == 200 and grant.json()["added"] is True
            acl = client.get("/api/v1/admin/documents/doc_3006/acl", headers=admin)
            assert "user:u_new" in acl.json()["acl"]
            revoke = client.delete(
                "/api/v1/admin/documents/doc_3006/acl/user:u_new", headers=admin
            )
            assert revoke.status_code == 200 and revoke.json()["removed"] is True

            last_admin = client.patch(
                "/api/v1/admin/users/u_admin", headers=admin, json={"active": False}
            )
            assert last_admin.status_code == 409
            assert last_admin.json()["detail"] == "last_admin"

            audit = client.get("/api/v1/admin/audit", headers=admin, params={"action": "acl_grant"})
            assert audit.status_code == 200
            assert any(item["resource_id"] == "doc_3006" for item in audit.json())


def test_daily_cost_limit_stops_further_chat_requests(server_factory, fake_llm, token_for):
    fake_llm.enqueue(
        chat_response(
            content="Expensive answer.",
            model="gpt-4o-mini",
            usage=(1_000_000, 1_000_000),
        )
    )
    overrides = _fake_overrides(
        fake_llm,
        model="gpt-4o-mini",
        daily_cost_limit_usd=0.1,
        max_cost_usd_per_run=10.0,
    )
    with server_factory(**overrides) as server:
        with httpx.Client(base_url=server.mcp_base_url, timeout=30) as client:
            alice = _headers(token_for("u_alice"))
            first = client.post("/api/v1/chat", headers=alice, json={"message": "One"})
            second = client.post("/api/v1/chat", headers=alice, json={"message": "Two"})
    assert first.status_code == 200, first.text
    assert first.json()["run"]["cost_usd"] > 0.1
    assert second.status_code == 429
    assert second.json()["detail"] == "daily_cost_limit_exceeded"
    assert len(fake_llm.requests) == 1


def test_admin_mutations_are_audited_and_duplicate_external_id_is_a_409(
    server_factory, token_for, services
):
    from sqlalchemy import select

    from enterprise_assistant.schema import AuditRecord

    with server_factory(openai_api_key=None, openai_base_url=None) as server:
        with httpx.Client(base_url=server.mcp_base_url, timeout=30) as client:
            admin = _headers(token_for("u_admin"))
            created = client.post(
                "/api/v1/admin/users",
                headers=admin,
                json={
                    "id": "u_ext",
                    "external_id": "ext-1",
                    "name": "External One",
                    "roles": ["researcher"],
                },
            )
            assert created.status_code == 201, created.text
            duplicate = client.post(
                "/api/v1/admin/users",
                headers=admin,
                json={
                    "id": "u_ext2",
                    "external_id": "ext-1",
                    "name": "External Two",
                    "roles": ["researcher"],
                },
            )
            assert duplicate.status_code == 409
            assert duplicate.json()["detail"] == "external_id_taken"

            self_change = client.patch(
                "/api/v1/admin/users/u_admin",
                headers=admin,
                json={"roles": ["admin", "research_manager"]},
            )
            assert self_change.status_code == 409
            assert self_change.json()["detail"] == "self_access_change_forbidden"

            listed = client.get("/api/v1/admin/users", headers=admin)
            assert listed.status_code == 200

    with services.database.session() as session:
        actions = [row.action for row in session.scalars(select(AuditRecord))]
    assert "user_created" in actions
    assert "admin_view_users" in actions


def test_deleting_a_conversation_removes_its_messages(
    server_factory, fake_llm, token_for, services
):
    from enterprise_assistant.schema import ChatMessage, Conversation

    fake_llm.enqueue(chat_response(content="Hello from the assistant."))
    with server_factory(**_fake_overrides(fake_llm)) as server:
        with httpx.Client(base_url=server.mcp_base_url, timeout=30) as client:
            alice = _headers(token_for("u_alice"))
            response = client.post("/api/v1/chat", headers=alice, json={"message": "Hi"})
            assert response.status_code == 200, response.text
            conversation_id = response.json()["conversation_id"]
            deleted = client.delete(f"/api/v1/conversations/{conversation_id}", headers=alice)
            assert deleted.status_code == 200
            assert client.get(f"/api/v1/conversations/{conversation_id}", headers=alice).status_code == 404
    with services.database.session() as session:
        assert session.get(Conversation, conversation_id) is None
        assert session.query(ChatMessage).count() == 0

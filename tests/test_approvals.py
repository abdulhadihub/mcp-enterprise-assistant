from __future__ import annotations

from dataclasses import replace

import pytest
from sqlalchemy import select

from enterprise_assistant.approvals import (
    ApprovalConflict,
    ApprovalForbidden,
    ApprovalNotFound,
    ApprovalService,
    ApprovalStateError,
)
from enterprise_assistant.crm import InvalidStage, NotFound
from enterprise_assistant.directory import Directory
from enterprise_assistant.schema import Approval, AuditRecord, FundingOpportunity


def _opportunity(services, funding_opportunity_id):
    with services.database.session() as session:
        return session.get(FundingOpportunity, funding_opportunity_id)


def test_propose_creates_pending_approval_without_changing_the_opportunity(services, users):
    alice = users["u_alice"]
    result = services.approvals.propose(
        alice,
        funding_opportunity_id="fo_2001",
        proposed_stage="submitted",
        reason="Requested by customer",
        trace_id="trace-1",
    )
    assert result["status"] == "pending"
    assert result["previous_stage"] == "proposal"
    assert _opportunity(services, "fo_2001").stage == "proposal"

    with services.database.session() as session:
        records = list(
            session.scalars(
                select(AuditRecord).where(AuditRecord.trace_id == "trace-1")
            )
        )
    assert any(
        record.action == "approval_proposed" and record.decision == "allowed"
        for record in records
    )


def test_approve_executes_once_and_is_idempotent(services, users):
    alice = users["u_alice"]
    proposal = services.approvals.propose(
        alice, funding_opportunity_id="fo_2001", proposed_stage="submitted"
    )
    first = services.approvals.approve(alice, proposal["id"])
    assert first["status"] == "executed"
    assert _opportunity(services, "fo_2001").stage == "submitted"

    second = services.approvals.approve(alice, proposal["id"])
    assert second["status"] == "executed"
    assert second["idempotent"] is True
    assert _opportunity(services, "fo_2001").stage == "submitted"

    with services.database.session() as session:
        audits = list(
            session.scalars(
                select(AuditRecord).where(AuditRecord.action == "approval_executed")
            )
        )
    assert len(audits) == 1
    assert audits[0].args["previous_stage"] == "proposal"
    assert audits[0].args["new_stage"] == "submitted"


def test_another_user_cannot_approve_or_reject(services, users):
    proposal = services.approvals.propose(
        users["u_alice"], funding_opportunity_id="fo_2001", proposed_stage="submitted"
    )
    with pytest.raises(ApprovalNotFound):
        services.approvals.approve(users["u_carol"], proposal["id"])
    with pytest.raises(ApprovalNotFound):
        services.approvals.reject(users["u_carol"], proposal["id"])
    assert _opportunity(services, "fo_2001").stage == "proposal"


def test_reject_keeps_the_opportunity_unchanged(services, users):
    proposal = services.approvals.propose(
        users["u_alice"], funding_opportunity_id="fo_2001", proposed_stage="submitted"
    )
    result = services.approvals.reject(users["u_alice"], proposal["id"], reason="Not now")
    assert result["status"] == "rejected"
    assert _opportunity(services, "fo_2001").stage == "proposal"
    assert services.approvals.reject(users["u_alice"], proposal["id"])["idempotent"] is True


def test_expired_approval_is_not_applied(services, settings, users):
    expiring = ApprovalService(
        services.database, services.audit, replace(settings, approval_ttl_minutes=-1)
    )
    proposal = expiring.propose(
        users["u_alice"], funding_opportunity_id="fo_2001", proposed_stage="submitted"
    )
    with pytest.raises(ApprovalStateError) as excinfo:
        services.approvals.approve(users["u_alice"], proposal["id"])
    assert excinfo.value.status == "expired"
    assert _opportunity(services, "fo_2001").stage == "proposal"


def test_stage_changed_after_proposal_causes_conflict(services, users):
    alice = users["u_alice"]
    proposal = services.approvals.propose(
        alice, funding_opportunity_id="fo_2002", proposed_stage="proposal"
    )
    with services.database.session() as session:
        funding = session.get(FundingOpportunity, "fo_2002")
        funding.stage = "outreach"
        session.commit()
    with pytest.raises(ApprovalConflict) as excinfo:
        services.approvals.approve(alice, proposal["id"])
    assert excinfo.value.reason == "stage_changed"
    assert excinfo.value.current_stage == "outreach"
    assert _opportunity(services, "fo_2002").stage == "outreach"
    with services.database.session() as session:
        approval = session.get(Approval, proposal["id"])
        assert approval.status == "conflict"


def test_permission_revoked_before_approval_blocks_execution(services, users):
    alice = users["u_alice"]
    proposal = services.approvals.propose(
        alice, funding_opportunity_id="fo_2001", proposed_stage="submitted"
    )
    Directory(services.database).update_user("u_alice", roles=[])
    alice_after = Directory(services.database).get("u_alice")
    with pytest.raises(ApprovalForbidden):
        services.approvals.approve(alice_after, proposal["id"])
    assert _opportunity(services, "fo_2001").stage == "proposal"


def test_propose_denied_for_hidden_opportunity_or_invalid_stage(services, users):
    with pytest.raises(NotFound) as excinfo:
        services.approvals.propose(
            users["u_bob"], funding_opportunity_id="fo_2001", proposed_stage="submitted"
        )
    assert excinfo.value.reason == "not_visible"
    with pytest.raises(InvalidStage):
        services.approvals.propose(
            users["u_alice"], funding_opportunity_id="fo_2001", proposed_stage="imaginary"
        )
    with pytest.raises(ApprovalConflict) as excinfo:
        services.approvals.propose(
            users["u_alice"], funding_opportunity_id="fo_2001", proposed_stage="proposal"
        )
    assert excinfo.value.reason == "already_in_stage"


def test_duplicate_pending_proposal_is_reused(services, users):
    first = services.approvals.propose(
        users["u_alice"], funding_opportunity_id="fo_2001", proposed_stage="submitted"
    )
    second = services.approvals.propose(
        users["u_alice"], funding_opportunity_id="fo_2001", proposed_stage="submitted"
    )
    assert first["id"] == second["id"]
    assert len(services.approvals.list_for_user(users["u_alice"], status="pending")) == 1

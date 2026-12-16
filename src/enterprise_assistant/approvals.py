"""Proposal and confirmation flow for funding stage changes."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from .config import Settings
from .crm import (
    STAGES,
    InvalidStage,
    NotFound,
    funding_visible,
    is_manager,
)
from .db import Database
from .models import User
from .schema import Approval, FundingOpportunity
from .tracing import AuditLog, as_utc, iso_z, utc_now


class ApprovalError(Exception):
    pass


class ApprovalNotFound(ApprovalError):
    pass


class ApprovalForbidden(ApprovalError):
    pass


class ApprovalConflict(ApprovalError):
    def __init__(self, reason: str, *, current_stage: str | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.current_stage = current_stage


class ApprovalStateError(ApprovalError):
    def __init__(self, status: str) -> None:
        super().__init__(status)
        self.status = status


class ApprovalService:
    def __init__(self, database: Database, audit: AuditLog, settings: Settings) -> None:
        self._database = database
        self._audit = audit
        self._settings = settings


    def _serialize(self, approval: Approval, funding: FundingOpportunity | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": approval.id,
            "funding_opportunity_id": approval.funding_opportunity_id,
            "requested_by": approval.requested_by,
            "previous_stage": approval.previous_stage,
            "proposed_stage": approval.proposed_stage,
            "reason": approval.reason,
            "status": approval.status,
            "trace_id": approval.trace_id,
            "created_at": iso_z(approval.created_at),
            "expires_at": iso_z(approval.expires_at),
            "decided_by": approval.decided_by,
            "decided_at": iso_z(approval.decided_at),
            "applied_at": iso_z(approval.applied_at),
            "decision_reason": approval.decision_reason,
        }
        if funding is not None:
            payload["funding_opportunity"] = {
                "id": funding.id,
                "name": funding.name,
                "stage": funding.stage,
                "version": funding.version,
                "updated_at": iso_z(funding.updated_at),
            }
        if approval.result:
            payload["result"] = approval.result
        return payload

    def _can_edit(self, user: User, funding: FundingOpportunity) -> bool:
        if not funding_visible(user, funding):
            return False
        if is_manager(user):
            return True
        return user.has_role("researcher") and funding.owner_id == user.id


    def propose(
        self,
        user: User,
        *,
        funding_opportunity_id: str,
        proposed_stage: str,
        reason: str = "",
        trace_id: str = "",
    ) -> dict[str, Any]:
        if proposed_stage not in STAGES:
            raise InvalidStage(proposed_stage)
        now = utc_now()
        with self._database.session() as session:
            funding = session.get(FundingOpportunity, funding_opportunity_id)
            if funding is None:
                raise NotFound("not_found")
            if not funding_visible(user, funding):
                raise NotFound("not_visible")
            if not self._can_edit(user, funding):
                raise ApprovalForbidden("not_owner")
            if funding.stage == proposed_stage:
                raise ApprovalConflict("already_in_stage", current_stage=funding.stage)

            existing = session.scalar(
                select(Approval).where(
                    Approval.funding_opportunity_id == funding_opportunity_id,
                    Approval.requested_by == user.id,
                    Approval.proposed_stage == proposed_stage,
                    Approval.status == "pending",
                )
            )
            if existing is not None:
                if as_utc(existing.expires_at) >= now:
                    return self._serialize(existing, funding)
                existing.status = "expired"
                existing.decided_at = now
                existing.decision_reason = "expired"
                session.commit()

            approval = Approval(
                id=str(uuid.uuid4()),
                funding_opportunity_id=funding_opportunity_id,
                requested_by=user.id,
                previous_stage=funding.stage,
                proposed_stage=proposed_stage,
                reason=reason[:1000],
                status="pending",
                trace_id=trace_id,
                expires_at=now + timedelta(minutes=self._settings.approval_ttl_minutes),
            )
            session.add(approval)
            self._audit.add(
                session,
                action="approval_proposed",
                decision="allowed",
                reason="proposed",
                trace_id=trace_id,
                user_id=user.id,
                tool="crm.propose_funding_stage_change",
                resource_type="funding_opportunity",
                resource_id=funding_opportunity_id,
                args={
                    "approval_id": approval.id,
                    "previous_stage": funding.stage,
                    "proposed_stage": proposed_stage,
                },
            )
            try:
                session.commit()
            except IntegrityError:
                # Another request created the pending proposal first.
                session.rollback()
                existing = session.scalar(
                    select(Approval).where(
                        Approval.funding_opportunity_id == funding_opportunity_id,
                        Approval.requested_by == user.id,
                        Approval.proposed_stage == proposed_stage,
                        Approval.status == "pending",
                    )
                )
                if existing is None:
                    raise
                current = session.get(FundingOpportunity, funding_opportunity_id)
                return self._serialize(existing, current)
            return self._serialize(approval, funding)


    def approve(self, user: User, approval_id: str) -> dict[str, Any]:
        now = utc_now()
        with self._database.session() as session:
            approval = session.get(Approval, approval_id, with_for_update=True)
            if approval is None or approval.requested_by != user.id:
                raise ApprovalNotFound(approval_id)
            if approval.status == "executed":
                funding = session.get(FundingOpportunity, approval.funding_opportunity_id)
                return {
                    **self._serialize(approval, funding),
                    "idempotent": True,
                }
            if approval.status != "pending":
                raise ApprovalStateError(approval.status)
            if as_utc(approval.expires_at) < now:
                approval.status = "expired"
                approval.decided_at = now
                approval.decision_reason = "expired"
                self._audit.add(
                    session,
                    action="approval_expired",
                    decision="denied",
                    reason="expired",
                    trace_id=approval.trace_id,
                    user_id=user.id,
                    resource_type="approval",
                    resource_id=approval.id,
                    args={"approval_id": approval.id},
                )
                session.commit()
                raise ApprovalStateError("expired")

            funding = session.get(
                FundingOpportunity, approval.funding_opportunity_id, with_for_update=True
            )
            if funding is None:
                approval.status = "conflict"
                approval.decided_at = now
                approval.decided_by = user.id
                approval.decision_reason = "funding_missing"
                self._audit.add(
                    session,
                    action="approval_failed",
                    decision="denied",
                    reason="funding_missing",
                    trace_id=approval.trace_id,
                    user_id=user.id,
                    resource_type="approval",
                    resource_id=approval.id,
                    args={"approval_id": approval.id},
                )
                session.commit()
                raise ApprovalConflict("funding_missing")

            if not self._can_edit(user, funding):
                approval.status = "rejected"
                approval.decided_at = now
                approval.decided_by = user.id
                approval.decision_reason = "permission_revoked"
                self._audit.add(
                    session,
                    action="approval_failed",
                    decision="denied",
                    reason="permission_revoked",
                    trace_id=approval.trace_id,
                    user_id=user.id,
                    resource_type="approval",
                    resource_id=approval.id,
                    args={"approval_id": approval.id},
                )
                session.commit()
                raise ApprovalForbidden("permission_revoked")

            if funding.stage != approval.previous_stage:
                approval.status = "conflict"
                approval.decided_at = now
                approval.decided_by = user.id
                approval.decision_reason = "stage_changed"
                self._audit.add(
                    session,
                    action="approval_failed",
                    decision="denied",
                    reason="stage_changed",
                    trace_id=approval.trace_id,
                    user_id=user.id,
                    resource_type="approval",
                    resource_id=approval.id,
                    args={
                        "approval_id": approval.id,
                        "expected_stage": approval.previous_stage,
                        "current_stage": funding.stage,
                    },
                )
                session.commit()
                raise ApprovalConflict("stage_changed", current_stage=funding.stage)

            previous_stage = funding.stage
            previous_version = funding.version or 1
            result = session.execute(
                update(FundingOpportunity)
                .where(
                    FundingOpportunity.id == funding.id,
                    FundingOpportunity.stage == approval.previous_stage,
                    FundingOpportunity.version == previous_version,
                )
                .values(
                    stage=approval.proposed_stage,
                    updated_at=now,
                    version=previous_version + 1,
                )
                .execution_options(synchronize_session=False)
            )
            if result.rowcount != 1:
                approval.status = "conflict"
                approval.decided_by = user.id
                approval.decided_at = now
                approval.decision_reason = "concurrent_update"
                self._audit.add(
                    session,
                    action="approval_failed",
                    decision="denied",
                    reason="concurrent_update",
                    trace_id=approval.trace_id,
                    user_id=user.id,
                    resource_type="approval",
                    resource_id=approval.id,
                    args={"approval_id": approval.id},
                )
                session.commit()
                raise ApprovalConflict("concurrent_update")

            approval.status = "executed"
            approval.decided_by = user.id
            approval.decided_at = now
            approval.applied_at = now
            approval.result = {
                "funding_opportunity_id": funding.id,
                "name": funding.name,
                "previous_stage": previous_stage,
                "stage": approval.proposed_stage,
                "version": previous_version + 1,
            }
            self._audit.add(
                session,
                action="approval_executed",
                decision="allowed",
                reason="confirmed_by_user",
                trace_id=approval.trace_id,
                user_id=user.id,
                resource_type="funding_opportunity",
                resource_id=funding.id,
                args={
                    "approval_id": approval.id,
                    "previous_stage": previous_stage,
                    "new_stage": approval.proposed_stage,
                    "funding_opportunity_version": previous_version + 1,
                },
            )
            session.commit()
            session.refresh(funding)
            return self._serialize(approval, funding)


    def reject(self, user: User, approval_id: str, *, reason: str = "") -> dict[str, Any]:
        now = utc_now()
        with self._database.session() as session:
            approval = session.get(Approval, approval_id, with_for_update=True)
            if approval is None or approval.requested_by != user.id:
                raise ApprovalNotFound(approval_id)
            if approval.status == "rejected":
                funding = session.get(FundingOpportunity, approval.funding_opportunity_id)
                return {**self._serialize(approval, funding), "idempotent": True}
            if approval.status != "pending":
                raise ApprovalStateError(approval.status)
            if as_utc(approval.expires_at) < now:
                approval.status = "expired"
                approval.decided_at = now
                approval.decision_reason = "expired"
                self._audit.add(
                    session,
                    action="approval_expired",
                    decision="denied",
                    reason="expired",
                    trace_id=approval.trace_id,
                    user_id=user.id,
                    resource_type="approval",
                    resource_id=approval.id,
                    args={"approval_id": approval.id},
                )
                session.commit()
                raise ApprovalStateError("expired")
            approval.status = "rejected"
            approval.decided_by = user.id
            approval.decided_at = now
            approval.decision_reason = reason[:500] or "rejected_by_user"
            self._audit.add(
                session,
                action="approval_rejected",
                decision="allowed",
                reason="rejected_by_user",
                trace_id=approval.trace_id,
                user_id=user.id,
                resource_type="approval",
                resource_id=approval.id,
                args={"approval_id": approval.id, "reason": reason[:500]},
            )
            session.commit()
            funding = session.get(FundingOpportunity, approval.funding_opportunity_id)
            return self._serialize(approval, funding)


    def list_for_user(
        self, user: User, *, status: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 100))
        with self._database.session() as session:
            statement = select(Approval).where(Approval.requested_by == user.id)
            if status:
                statement = statement.where(Approval.status == status)
            approvals = list(
                session.scalars(
                    statement.order_by(Approval.created_at.desc()).limit(limit)
                )
            )
            result = []
            for approval in approvals:
                funding = session.get(FundingOpportunity, approval.funding_opportunity_id)
                result.append(self._serialize(approval, funding))
            return result

    def pending_for_run(self, trace_id: str) -> list[dict[str, Any]]:
        if not trace_id:
            return []
        with self._database.session() as session:
            approvals = list(
                session.scalars(
                    select(Approval)
                    .where(Approval.trace_id == trace_id, Approval.status == "pending")
                    .order_by(Approval.created_at)
                )
            )
            return [self._serialize(approval) for approval in approvals]

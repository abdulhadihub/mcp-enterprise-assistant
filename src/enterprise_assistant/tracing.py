"""Run traces, audit records and cleanup."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, select, update

from .db import Database
from .redaction import redact
from .schema import Approval, AuditRecord, CostReservation, Run, Span

logger = logging.getLogger(__name__)


class AuditError(RuntimeError):
    """An audit record could not be persisted."""


def utc_now() -> datetime:
    return datetime.now(UTC)


def new_trace_id() -> str:
    return uuid.uuid4().hex


def as_utc(value: datetime) -> datetime:
    """Treat stored timestamps as UTC."""

    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def iso_z(value: datetime | None) -> str | None:
    if value is None:
        return None
    return as_utc(value).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class AuditLog:
    def __init__(self, database: Database, *, redact_pii: bool = True) -> None:
        self._database = database
        self._redact_pii = redact_pii

    def _build_row(
        self,
        *,
        action: str,
        decision: str,
        reason: str = "",
        trace_id: str = "",
        user_id: str | None = None,
        tool: str | None = None,
        resource_type: str | None = None,
        resource_id: str | None = None,
        args: dict[str, Any] | None = None,
        latency_ms: float | None = None,
    ) -> AuditRecord:
        return AuditRecord(
            ts=utc_now(),
            trace_id=trace_id or "",
            user_id=user_id,
            action=action,
            tool=tool,
            resource_type=resource_type,
            resource_id=resource_id,
            decision=decision,
            reason=reason[:128],
            args=redact(args or {}, redact_pii=self._redact_pii),
            latency_ms=latency_ms,
        )

    def add(
        self,
        session,  # type: ignore[no-untyped-def]
        *,
        action: str,
        decision: str,
        reason: str = "",
        trace_id: str = "",
        user_id: str | None = None,
        tool: str | None = None,
        resource_type: str | None = None,
        resource_id: str | None = None,
        args: dict[str, Any] | None = None,
        latency_ms: float | None = None,
    ) -> None:
        """Add a record to an existing transaction (the caller commits)."""

        session.add(
            self._build_row(
                action=action,
                decision=decision,
                reason=reason,
                trace_id=trace_id,
                user_id=user_id,
                tool=tool,
                resource_type=resource_type,
                resource_id=resource_id,
                args=args,
                latency_ms=latency_ms,
            )
        )

    def record(
        self,
        *,
        action: str,
        decision: str,
        reason: str = "",
        trace_id: str = "",
        user_id: str | None = None,
        tool: str | None = None,
        resource_type: str | None = None,
        resource_id: str | None = None,
        args: dict[str, Any] | None = None,
        latency_ms: float | None = None,
    ) -> None:
        try:
            with self._database.session() as session:
                self.add(
                    session,
                    action=action,
                    decision=decision,
                    reason=reason,
                    trace_id=trace_id,
                    user_id=user_id,
                    tool=tool,
                    resource_type=resource_type,
                    resource_id=resource_id,
                    args=args,
                    latency_ms=latency_ms,
                )
                session.commit()
        except Exception as exc:  # pragma: no cover - depends on DB outage
            logger.exception("failed to write audit record", extra={"event": "audit_write_failed"})
            raise AuditError("audit log is unavailable") from exc


class RunRecorder:
    """Persist the lifecycle of one run and its spans."""

    def __init__(
        self,
        database: Database,
        *,
        trace_id: str,
        user_id: str,
        conversation_id: str | None = None,
        redact_pii: bool = True,
    ) -> None:
        self.database = database
        self.trace_id = trace_id
        self.user_id = user_id
        self.conversation_id = conversation_id
        self._redact_pii = redact_pii

    def start(self, *, request: str, model: str, provider: str) -> None:
        row = Run(
            id=self.trace_id,
            conversation_id=self.conversation_id,
            user_id=self.user_id,
            request=request,
            model=model,
            provider=provider,
            status="running",
        )
        with self.database.session() as session:
            session.add(row)
            session.commit()

    def add_span(
        self,
        *,
        kind: str,
        name: str,
        status: str = "ok",
        server: str | None = None,
        tool: str | None = None,
        step: int | None = None,
        started_at: datetime | None = None,
        latency_ms: float = 0.0,
        attributes: dict[str, Any] | None = None,
    ) -> None:
        row = Span(
            run_id=self.trace_id,
            kind=kind,
            name=name[:128],
            server=server,
            tool=tool,
            step=step,
            status=status,
            started_at=started_at or utc_now(),
            latency_ms=round(latency_ms, 3),
            attributes=redact(attributes or {}, redact_pii=self._redact_pii),
        )
        try:
            with self.database.session() as session:
                session.add(row)
                session.commit()
        except Exception:  # pragma: no cover - depends on DB outage
            logger.exception("failed to write span", extra={"trace_id": self.trace_id})
            raise

    def finish(
        self,
        *,
        status: str,
        answer: str = "",
        error: str | None = None,
        steps: int = 0,
        model: str = "",
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        cost_usd: float = 0.0,
        latency_ms: float = 0.0,
    ) -> None:
        with self.database.session() as session:
            row = session.get(Run, self.trace_id)
            if row is None:  # pragma: no cover - start() is always called first
                row = Run(
                    id=self.trace_id,
                    conversation_id=self.conversation_id,
                    user_id=self.user_id,
                    request="",
                )
                session.add(row)
            row.status = status
            row.answer = answer
            row.error = error
            row.steps = steps
            row.model = model or row.model
            row.prompt_tokens = prompt_tokens
            row.completion_tokens = completion_tokens
            row.cost_usd = cost_usd
            row.latency_ms = latency_ms
            row.ended_at = utc_now()
            session.commit()


def prune_data(
    database: Database,
    *,
    trace_retention_days: int,
    audit_retention_days: int,
    now: datetime | None = None,
) -> dict[str, int]:
    """Delete expired runs/spans and old audit rows, and expire old approvals."""

    now = now or utc_now()
    trace_cutoff = now - timedelta(days=trace_retention_days)
    audit_cutoff = now - timedelta(days=audit_retention_days)
    counts = {
        "runs": 0,
        "spans": 0,
        "audit": 0,
        "approvals_expired": 0,
        "reservations_expired": 0,
    }
    with database.session() as session:
        old_run_ids = list(
            session.scalars(select(Run.id).where(Run.created_at < trace_cutoff))
        )
        if old_run_ids:
            span_result = session.execute(
                delete(Span).where(Span.run_id.in_(old_run_ids))
            )
            counts["spans"] = span_result.rowcount or 0
            run_result = session.execute(delete(Run).where(Run.id.in_(old_run_ids)))
            counts["runs"] = run_result.rowcount or 0
        audit_result = session.execute(
            delete(AuditRecord).where(AuditRecord.ts < audit_cutoff)
        )
        counts["audit"] = audit_result.rowcount or 0
        approval_result = session.execute(
            update(Approval)
            .where(Approval.status == "pending", Approval.expires_at < now)
            .values(status="expired", decided_at=now, decision_reason="expired")
        )
        counts["approvals_expired"] = approval_result.rowcount or 0
        reservation_result = session.execute(
            delete(CostReservation).where(CostReservation.expires_at < now)
        )
        counts["reservations_expired"] = reservation_result.rowcount or 0
        session.commit()
    return counts

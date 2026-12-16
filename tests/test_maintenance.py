from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from enterprise_assistant.ratelimit import SlidingWindowLimiter
from enterprise_assistant.redaction import redact
from enterprise_assistant.schema import Approval, AuditRecord, FundingOpportunity, Run, Span
from enterprise_assistant.tracing import prune_data, utc_now


def test_redaction_removes_secrets_pii_and_long_values():
    payload = redact(
        {
            "query": "contact alice@example.test",
            "password": "hunter2",
            "nested": {"authorization": "Bearer abc", "note": "x" * 1000},
            "items": list(range(100)),
        }
    )
    assert "alice@example.test" not in payload["query"]
    assert "[email]" in payload["query"]
    assert payload["password"] == "[redacted]"
    assert payload["nested"]["authorization"] == "[redacted]"
    assert payload["nested"]["note"].endswith("[truncated]")
    assert payload["items"][-1] == "...[truncated]"


def test_audit_log_redacts_arguments_before_persisting(services):
    services.audit.record(
        action="tool_call",
        tool="crm.search_contacts",
        user_id="u_alice",
        decision="allowed",
        reason="ok",
        args={"query": "alice@example.test", "token": "secret-token"},
    )
    with services.database.session() as session:
        record = session.scalars(
            select(AuditRecord).order_by(AuditRecord.id.desc()).limit(1)
        ).one()
    assert record.args["token"] == "[redacted]"
    assert record.args["query"] == "[email]"


def test_rate_limiter_enforces_a_sliding_window():
    now = [0.0]
    limiter = SlidingWindowLimiter(clock=lambda: now[0])
    assert limiter.allow("u_alice", limit=2, window_seconds=60)
    assert limiter.allow("u_alice", limit=2, window_seconds=60)
    assert not limiter.allow("u_alice", limit=2, window_seconds=60)
    now[0] = 61.0
    assert limiter.allow("u_alice", limit=2, window_seconds=60)
    assert limiter.allow("u_other", limit=1, window_seconds=60)


def test_prune_removes_old_runs_spans_audit_and_expires_approvals(services, users):
    now = utc_now()
    old = now - timedelta(days=400)
    with services.database.session() as session:
        session.add(
            Run(
                id="old-run",
                user_id="u_alice",
                request="old",
                model="scripted",
                provider="scripted",
                status="ok",
                created_at=old,
                ended_at=old,
            )
        )
        session.add(
            Span(
                run_id="old-run",
                kind="tool",
                name="crm.search_contacts",
                status="ok",
                started_at=old,
                attributes={},
            )
        )
        session.add(
            AuditRecord(
                ts=old,
                trace_id="old-run",
                user_id="u_alice",
                action="tool_call",
                decision="denied",
                reason="not_visible",
            )
        )
        session.add(
            Approval(
                id="old-approval",
                funding_opportunity_id="fo_2001",
                requested_by="u_alice",
                previous_stage="proposal",
                proposed_stage="submitted",
                status="pending",
                created_at=old,
                expires_at=old + timedelta(minutes=30),
            )
        )
        session.commit()

    counts = prune_data(
        services.database, trace_retention_days=30, audit_retention_days=180, now=now
    )
    assert counts["runs"] == 1
    assert counts["spans"] == 1
    assert counts["audit"] == 1
    assert counts["approvals_expired"] == 1

    with services.database.session() as session:
        assert session.get(Run, "old-run") is None
        assert session.get(Approval, "old-approval").status == "expired"
        assert session.get(FundingOpportunity, "fo_2001").stage == "proposal"

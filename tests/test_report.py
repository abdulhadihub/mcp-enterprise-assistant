from __future__ import annotations

from enterprise_assistant.report import build_report
from enterprise_assistant.schema import AuditRecord, Run, Span
from enterprise_assistant.tracing import utc_now


def _seed_run(services):
    now = utc_now()
    with services.database.session() as session:
        session.add(
            Run(
                id="t1",
                user_id="u_alice",
                request="hi",
                model="scripted",
                provider="scripted",
                status="ok",
                answer="hello",
                steps=1,
                prompt_tokens=10,
                completion_tokens=5,
                cost_usd=0.0,
                latency_ms=20.0,
                created_at=now,
                ended_at=now,
            )
        )
        session.add(
            Span(
                run_id="t1",
                kind="llm",
                name="completion",
                status="ok",
                step=1,
                started_at=now,
                latency_ms=12.0,
                attributes={"model": "scripted"},
            )
        )
        session.add(
            Span(
                run_id="t1",
                kind="tool",
                name="crm.search_contacts",
                server="crm",
                tool="search_contacts",
                status="ok",
                step=1,
                started_at=now,
                latency_ms=4.0,
                attributes={},
            )
        )
        session.add(
            AuditRecord(
                trace_id="t1",
                user_id="u_alice",
                action="tool_call",
                tool="crm.search_contacts",
                resource_type="tool",
                resource_id="crm.search_contacts",
                decision="allowed",
                reason="ok",
                args={},
            )
        )
        session.add(
            AuditRecord(
                trace_id="t1",
                user_id="u_alice",
                action="tool_call",
                tool="sharepoint.get_document",
                resource_type="tool",
                resource_id="sharepoint.get_document",
                decision="denied",
                reason="not_visible",
                args={},
            )
        )
        session.commit()


def test_dashboard_is_built_from_the_database(services, tmp_path):
    _seed_run(services)
    out_path = tmp_path / "dashboard.html"
    summary = build_report(services.database, out_path)

    assert summary["runs"] == 1
    assert summary["completed"] == 1
    assert summary["success_rate"] == 1.0
    assert summary["tool_calls"] == 1
    assert summary["llm_calls"] == 1
    assert summary["authorization"]["allowed"] == 1
    assert summary["authorization"]["denied"] == 1
    assert summary["tools"]["crm.search_contacts"]["calls"] == 1
    html = out_path.read_text(encoding="utf-8")
    assert "Recent runs" in html
    assert "Cost by user" in html
    assert "Authorization" in html

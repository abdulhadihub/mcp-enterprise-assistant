from __future__ import annotations

from enterprise_assistant.process import build_event_log, summarize_event_log
from enterprise_assistant.schema import Run, Span
from enterprise_assistant.tracing import utc_now


def test_runs_and_tool_spans_map_to_a_case_centric_event_log(services):
    now = utc_now()
    with services.database.session() as session:
        session.add(
            Run(
                id="t1",
                user_id="u_alice",
                request="check Acme",
                model="scripted",
                provider="scripted",
                status="ok",
                answer="ok",
                prompt_tokens=10,
                completion_tokens=4,
                cost_usd=0.0001,
                latency_ms=100.0,
                created_at=now,
                ended_at=now,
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
                started_at=now,
                latency_ms=4.2,
                attributes={},
            )
        )
        session.add(
            Span(
                run_id="t1",
                kind="tool",
                name="sharepoint.get_document",
                server="sharepoint",
                tool="get_document",
                status="error",
                started_at=now,
                latency_ms=2.1,
                attributes={"error": "not_found"},
            )
        )
        session.commit()

    rows = build_event_log(services.database)
    assert len(rows) == 4
    assert [row["activity"] for row in rows] == [
        "request_received",
        "tool:crm.search_contacts",
        "tool:sharepoint.get_document",
        "response_sent",
    ]
    assert rows[1]["status"] == "ok"
    assert rows[2]["status"] == "error"
    assert rows[2]["error"] == "not_found"
    assert rows[0]["case_request"] == "check Acme"
    assert rows[0]["run_status"] == "ok"
    assert rows[0]["resource"] == "u_alice"

    summary = summarize_event_log(rows)
    assert summary["cases"] == 1
    assert len(summary["variants"]) == 1
    assert summary["activities"]["request_received"] == 1

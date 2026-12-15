from __future__ import annotations

import json

from enterprise_assistant.process import build_event_log, summarize_event_log


def test_traces_map_to_a_case_centric_event_log(tmp_path):
    trace_path = tmp_path / "traces.jsonl"
    events = [
        {"ts": "2026-01-01T10:00:00Z", "trace_id": "t1", "event": "run_start", "user": "u_alice", "request": "check Acme", "model": "scripted"},
        {"ts": "2026-01-01T10:00:01Z", "trace_id": "t1", "event": "tool_result", "user": "u_alice", "server": "crm", "tool": "search_contacts", "ok": True, "latency_ms": 4.2},
        {"ts": "2026-01-01T10:00:02Z", "trace_id": "t1", "event": "tool_result", "user": "u_alice", "server": "sharepoint", "tool": "get_document", "ok": False, "latency_ms": 2.1, "error": "not_found"},
        {"ts": "2026-01-01T10:00:03Z", "trace_id": "t1", "event": "run_end", "user": "u_alice", "status": "ok", "prompt_tokens": 10, "completion_tokens": 4, "cost_usd": 0.0001},
        {"ts": "2026-01-01T10:01:00Z", "trace_id": "t2", "event": "run_start", "user": "u_bob", "request": "hello", "model": "scripted"},
        {"ts": "2026-01-01T10:01:01Z", "trace_id": "t2", "event": "run_end", "user": "u_bob", "status": "error", "prompt_tokens": 3, "completion_tokens": 0, "cost_usd": 0.0},
    ]
    trace_path.write_text(
        "\n".join(json.dumps(event) for event in events) + "\n", encoding="utf-8"
    )

    rows = build_event_log(trace_path)

    assert len(rows) == 6
    t1 = [row for row in rows if row["case_id"] == "t1"]
    assert [row["activity"] for row in t1] == [
        "request_received",
        "tool:crm.search_contacts",
        "tool:sharepoint.get_document",
        "response_sent",
    ]
    assert t1[1]["status"] == "ok"
    assert t1[2]["status"] == "error"
    assert t1[2]["error"] == "not_found"
    assert t1[0]["case_request"] == "check Acme"
    assert t1[0]["run_status"] == "ok"

    summary = summarize_event_log(rows)
    assert summary["cases"] == 2
    assert len(summary["variants"]) == 2
    assert summary["activities"]["request_received"] == 2

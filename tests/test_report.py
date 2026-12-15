from __future__ import annotations

import json

from enterprise_assistant.report import build_report


def test_dashboard_is_built_from_traces(tmp_path):
    trace_path = tmp_path / "traces.jsonl"
    events = [
        {"ts": "2026-01-01T10:00:00Z", "trace_id": "t1", "event": "run_start", "user": "u_alice", "request": "hi", "model": "scripted"},
        {"ts": "2026-01-01T10:00:00Z", "trace_id": "t1", "event": "llm_call", "user": "u_alice", "step": 1, "model": "scripted", "prompt_tokens": 10, "completion_tokens": 5, "cost_usd": 0.0, "latency_ms": 12.0, "usage_source": "estimated", "n_tool_calls": 0},
        {"ts": "2026-01-01T10:00:00Z", "trace_id": "t1", "event": "run_end", "user": "u_alice", "status": "ok", "steps": 1, "model": "scripted", "prompt_tokens": 10, "completion_tokens": 5, "cost_usd": 0.0, "latency_ms": 20.0, "tool_calls": 0, "answer_preview": "hello"},
    ]
    trace_path.write_text(
        "\n".join(json.dumps(event) for event in events) + "\n", encoding="utf-8"
    )
    out_path = tmp_path / "dashboard.html"

    summary = build_report(trace_path=trace_path, out_path=out_path, audit_path=None)

    assert summary["runs"] == 1
    assert summary["completed"] == 1
    assert summary["success_rate"] == 1.0
    html = out_path.read_text(encoding="utf-8")
    assert "Recent runs" in html
    assert "Cost by user" in html

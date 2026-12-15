"""Build a static quality/cost dashboard from the JSONL traces and audit log."""

from __future__ import annotations

import html
import json
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    records: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            records.append(json.loads(line))
    return records


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round((pct / 100) * (len(ordered) - 1))))
    return ordered[index]


def _collect(events: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    runs: dict[str, dict[str, Any]] = {}
    tools: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"calls": 0, "errors": 0, "latency": []}
    )

    for event in events:
        trace_id = event.get("trace_id")
        if not trace_id:
            continue
        run = runs.setdefault(
            trace_id,
            {
                "trace_id": trace_id,
                "user": event.get("user", ""),
                "request": "",
                "model": "",
                "status": "incomplete",
                "ts": event.get("ts", ""),
                "steps": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "cost_usd": 0.0,
                "latency_ms": 0.0,
                "llm_calls": 0,
                "tool_calls": 0,
                "tool_errors": 0,
            },
        )
        kind = event.get("event")
        if kind == "run_start":
            run["request"] = event.get("request", "")
            run["model"] = event.get("model", "")
        elif kind == "llm_call":
            run["llm_calls"] += 1
        elif kind == "tool_result":
            run["tool_calls"] += 1
            if not event.get("ok"):
                run["tool_errors"] += 1
            tool_name = f"{event.get('server', '?')}.{event.get('tool', '?')}"
            stats = tools[tool_name]
            stats["calls"] += 1
            if not event.get("ok"):
                stats["errors"] += 1
            if event.get("latency_ms") is not None:
                stats["latency"].append(float(event["latency_ms"]))
        elif kind == "run_end":
            run["status"] = event.get("status", "unknown")
            run["steps"] = event.get("steps", 0)
            run["prompt_tokens"] = event.get("prompt_tokens", 0)
            run["completion_tokens"] = event.get("completion_tokens", 0)
            run["cost_usd"] = event.get("cost_usd", 0.0) or 0.0
            run["latency_ms"] = event.get("latency_ms", 0.0) or 0.0
            run["model"] = event.get("model", run["model"])

    return sorted(runs.values(), key=lambda r: r["ts"]), dict(tools)


def _summary(runs: list[dict[str, Any]], tools: dict[str, dict[str, Any]]) -> dict[str, Any]:
    total = len(runs)
    completed = sum(1 for r in runs if r["status"] == "ok")
    tool_calls = sum(r["tool_calls"] for r in runs)
    tool_errors = sum(r["tool_errors"] for r in runs)
    latencies = [float(r["latency_ms"]) for r in runs if r["latency_ms"]]
    return {
        "runs": total,
        "completed": completed,
        "success_rate": round(completed / total, 3) if total else 0.0,
        "tool_calls": tool_calls,
        "tool_error_rate": round(tool_errors / tool_calls, 3) if tool_calls else 0.0,
        "prompt_tokens": sum(int(r["prompt_tokens"]) for r in runs),
        "completion_tokens": sum(int(r["completion_tokens"]) for r in runs),
        "cost_usd": round(sum(float(r["cost_usd"]) for r in runs), 8),
        "cost_per_success_usd": round(
            sum(float(r["cost_usd"]) for r in runs) / completed, 8
        ) if completed else 0.0,
        "p50_latency_ms": round(statistics.median(latencies), 1) if latencies else 0.0,
        "p95_latency_ms": round(_percentile(latencies, 95), 1) if latencies else 0.0,
        "tools": {
            name: {
                "calls": stats["calls"],
                "errors": stats["errors"],
                "error_rate": round(stats["errors"] / stats["calls"], 3) if stats["calls"] else 0.0,
                "avg_latency_ms": round(statistics.mean(stats["latency"]), 1)
                if stats["latency"]
                else 0.0,
            }
            for name, stats in tools.items()
        },
    }


def _money(value: float) -> str:
    if value == 0:
        return "$0"
    if value < 0.01:
        return f"${value:.5f}"
    return f"${value:.2f}"


def _bars(items: list[tuple[str, float]], *, money: bool = False) -> str:
    if not items:
        return '<p class="muted">No data yet.</p>'
    peak = max(value for _, value in items) or 1.0
    rows = []
    for label, value in items:
        width = max(2.0, 100 * value / peak)
        shown = _money(value) if money else f"{value:g}"
        rows.append(
            '<div class="bar-row">'
            f'<span class="bar-label">{html.escape(label)}</span>'
            f'<span class="bar-track"><span class="bar-fill" style="width:{width:.1f}%"></span></span>'
            f'<span class="bar-value">{html.escape(shown)}</span>'
            "</div>"
        )
    return "".join(rows)


def _table(headers: list[str], rows: list[list[str]]) -> str:
    head = "".join(f"<th>{html.escape(header)}</th>" for header in headers)
    if not rows:
        return f'<table><thead><tr>{head}</tr></thead><tbody><tr><td colspan="{len(headers)}" class="muted">No data yet.</td></tr></tbody></table>'
    body = "".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows
    )
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def _audit_section(audit_path: Path | None) -> tuple[dict[str, Any], str]:
    records = _read_jsonl(audit_path) if audit_path else []
    decisions = Counter(record.get("decision", "unknown") for record in records)
    denied_reasons = Counter(
        f"{record.get('tool', '?')}: {record.get('reason', '?')}"
        for record in records
        if record.get("decision") == "denied"
    )
    summary = {
        "allowed": decisions.get("allowed", 0),
        "denied": decisions.get("denied", 0),
        "error": decisions.get("error", 0),
    }
    rows = [
        [html.escape(tool), str(count)]
        for tool, count in denied_reasons.most_common(10)
    ]
    section = (
        '<section><h2>Authorization</h2>'
        f'<p>Allowed: <b>{summary["allowed"]}</b> &nbsp; Denied: <b>{summary["denied"]}</b> '
        f'&nbsp; Server errors: <b>{summary["error"]}</b></p>'
        + _table(["Denied tool / reason", "Count"], rows)
        + "</section>"
    )
    return summary, section


CSS = """
:root { color-scheme: light; }
* { box-sizing: border-box; }
body { margin: 0; padding: 32px; font-family: ui-sans-serif, system-ui, -apple-system, Segoe UI, sans-serif; background: #f5f6f8; color: #17202a; }
h1 { margin: 0 0 4px; font-size: 24px; }
h2 { font-size: 16px; margin: 0 0 12px; }
.subtitle { color: #5b6b7b; margin: 0 0 24px; font-size: 13px; }
.cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 12px; margin-bottom: 24px; }
.card { background: #fff; border: 1px solid #dfe4ea; border-radius: 8px; padding: 14px 16px; }
.card .label { font-size: 11px; text-transform: uppercase; letter-spacing: .06em; color: #6b7a8a; }
.card .value { font-size: 22px; font-weight: 650; margin-top: 4px; }
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 16px; margin-bottom: 24px; }
section, .panel { background: #fff; border: 1px solid #dfe4ea; border-radius: 8px; padding: 18px 20px; margin-bottom: 16px; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th { text-align: left; font-weight: 600; color: #5b6b7b; border-bottom: 1px solid #dfe4ea; padding: 6px 8px; }
td { border-bottom: 1px solid #eef1f4; padding: 6px 8px; vertical-align: top; }
.muted { color: #8a97a6; }
.bar-row { display: grid; grid-template-columns: 150px 1fr 70px; align-items: center; gap: 8px; margin: 6px 0; font-size: 12px; }
.bar-track { background: #eef1f4; height: 10px; border-radius: 5px; overflow: hidden; }
.bar-fill { display: block; height: 100%; background: #2f6fed; }
.bar-value { text-align: right; color: #3d4c5c; }
code { background: #eef1f4; padding: 1px 4px; border-radius: 3px; }
"""


def build_report(
    *,
    trace_path: Path,
    out_path: Path,
    audit_path: Path | None = None,
    title: str = "Enterprise MCP assistant - quality and cost",
) -> dict[str, Any]:
    events = _read_jsonl(trace_path)
    runs, tools = _collect(events)
    summary = _summary(runs, tools)
    audit_summary, audit_section = _audit_section(audit_path)

    user_stats: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"runs": 0, "ok": 0, "cost": 0.0, "prompt": 0, "completion": 0}
    )
    for run in runs:
        stats = user_stats[run["user"] or "unknown"]
        stats["runs"] += 1
        stats["ok"] += 1 if run["status"] == "ok" else 0
        stats["cost"] += float(run["cost_usd"])
        stats["prompt"] += int(run["prompt_tokens"])
        stats["completion"] += int(run["completion_tokens"])

    cost_items = [
        (user, stats["cost"]) for user, stats in sorted(user_stats.items())
    ]
    tool_items = [(name, stats["calls"]) for name, stats in sorted(tools.items())]

    tool_rows = [
        [
            html.escape(name),
            str(stats["calls"]),
            str(stats["errors"]),
            f'{stats["error_rate"]:.0%}',
            f'{stats["avg_latency_ms"]:.0f} ms',
        ]
        for name, stats in sorted(summary["tools"].items())
    ]
    user_rows = [
        [
            html.escape(user),
            str(stats["runs"]),
            str(stats["ok"]),
            f'{stats["prompt"] + stats["completion"]}',
            html.escape(_money(stats["cost"])),
        ]
        for user, stats in sorted(user_stats.items())
    ]
    run_rows = [
        [
            html.escape(run["ts"].replace("T", " ")[:19]),
            html.escape(run["user"] or ""),
            html.escape(run["status"]),
            str(run["steps"]),
            str(run["tool_calls"]),
            html.escape(_money(float(run["cost_usd"]))),
            f'{float(run["latency_ms"]):.0f} ms',
            html.escape((run["request"] or "")[:70]),
        ]
        for run in runs[-20:][::-1]
    ]

    cards = [
        ("Runs", str(summary["runs"])),
        ("Success rate", f'{summary["success_rate"]:.0%}'),
        ("Tool error rate", f'{summary["tool_error_rate"]:.1%}'),
        ("Cost", _money(summary["cost_usd"])),
        ("Cost / success", _money(summary["cost_per_success_usd"])),
        ("p95 latency", f'{summary["p95_latency_ms"]:.0f} ms'),
    ]
    cards_html = "".join(
        f'<div class="card"><div class="label">{html.escape(label)}</div>'
        f'<div class="value">{html.escape(value)}</div></div>'
        for label, value in cards
    )

    document = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<style>{CSS}</style>
</head>
<body>
<h1>{html.escape(title)}</h1>
<p class="subtitle">Built from <code>{html.escape(str(trace_path))}</code>. Sample data; the scripted provider reports estimated usage.</p>
<div class="cards">{cards_html}</div>
<div class="grid">
  <div class="panel"><h2>Cost by user</h2>{_bars(cost_items, money=True)}</div>
  <div class="panel"><h2>Tool calls</h2>{_bars(tool_items)}</div>
</div>
<section><h2>Tools</h2>{_table(["Tool", "Calls", "Errors", "Error rate", "Avg latency"], tool_rows)}</section>
<section><h2>Users</h2>{_table(["User", "Runs", "OK", "Tokens", "Cost"], user_rows)}</section>
{audit_section}
<section><h2>Recent runs</h2>{_table(["Time (UTC)", "User", "Status", "Steps", "Tools", "Cost", "Latency", "Request"], run_rows)}</section>
</body>
</html>
"""

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(document, encoding="utf-8")
    summary["authorization"] = audit_summary
    summary["users"] = len(user_stats)
    summary["output"] = str(out_path)
    return summary

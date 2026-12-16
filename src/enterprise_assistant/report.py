"""Build the quality and cost dashboard from the database."""

from __future__ import annotations

import html
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from sqlalchemy import case, func, select

from .db import Database
from .schema import Approval, AuditRecord, Run, Span
from .tracing import iso_z


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round((pct / 100) * (len(ordered) - 1))))
    return ordered[index]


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
        return (
            f'<table><thead><tr>{head}</tr></thead><tbody><tr>'
            f'<td colspan="{len(headers)}" class="muted">No data yet.</td></tr></tbody></table>'
        )
    body = "".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows
    )
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def _collect(database: Database) -> dict[str, Any]:
    with database.session() as session:
        runs = list(
            session.scalars(select(Run).order_by(Run.created_at.desc()).limit(5000))
        )
        tool_rows = session.execute(
            select(
                Span.server,
                Span.tool,
                func.count(Span.id),
                func.sum(case((Span.status != "ok", 1), else_=0)),
                func.avg(Span.latency_ms),
            )
            .where(Span.kind == "tool")
            .group_by(Span.server, Span.tool)
        ).all()
        llm_calls = int(
            session.scalar(
                select(func.count()).select_from(Span).where(Span.kind == "llm", Span.status == "ok")
            )
            or 0
        )
        llm_errors = int(
            session.scalar(
                select(func.count())
                .select_from(Span)
                .where(Span.kind == "llm", Span.status != "ok")
            )
            or 0
        )
        audit_rows = session.execute(
            select(AuditRecord.decision, func.count()).group_by(AuditRecord.decision)
        ).all()
        denied_rows = session.execute(
            select(AuditRecord.reason, func.count())
            .where(AuditRecord.decision == "denied")
            .group_by(AuditRecord.reason)
            .order_by(func.count().desc())
            .limit(10)
        ).all()
        approval_rows = session.execute(
            select(Approval.status, func.count()).group_by(Approval.status)
        ).all()
        recent = list(
            session.scalars(select(Run).order_by(Run.created_at.desc()).limit(20))
        )

    tool_stats: dict[str, dict[str, Any]] = {}
    for server, tool, calls, errors, avg_latency in tool_rows:
        name = f"{server or '?'}.{tool or '?'}"
        tool_stats[name] = {
            "calls": int(calls or 0),
            "errors": int(errors or 0),
            "avg_latency_ms": round(float(avg_latency or 0.0), 1),
        }
    audit_counts = Counter()
    for decision, count in audit_rows:
        audit_counts[decision] = int(count)
    denial_reasons = {str(reason): int(count) for reason, count in denied_rows}
    approval_counts = {str(status): int(count) for status, count in approval_rows}
    return {
        "runs": runs,
        "tool_stats": tool_stats,
        "llm_calls": llm_calls,
        "llm_errors": llm_errors,
        "audit": {
            "allowed": audit_counts.get("allowed", 0),
            "denied": audit_counts.get("denied", 0),
            "error": audit_counts.get("error", 0),
        },
        "denial_reasons": denial_reasons,
        "approvals": approval_counts,
        "recent": recent,
    }


def _summary(runs: list[Run], tool_stats: dict[str, dict[str, Any]], data: dict[str, Any]) -> dict[str, Any]:
    total = len(runs)
    completed = sum(1 for run in runs if run.status == "ok")
    tool_calls = sum(stats["calls"] for stats in tool_stats.values())
    tool_errors = sum(stats["errors"] for stats in tool_stats.values())
    latencies = [float(run.latency_ms) for run in runs if run.latency_ms]
    return {
        "runs": total,
        "completed": completed,
        "success_rate": round(completed / total, 3) if total else 0.0,
        "tool_calls": tool_calls,
        "tool_error_rate": round(tool_errors / tool_calls, 3) if tool_calls else 0.0,
        "llm_calls": data["llm_calls"],
        "llm_errors": data["llm_errors"],
        "prompt_tokens": sum(int(run.prompt_tokens) for run in runs),
        "completion_tokens": sum(int(run.completion_tokens) for run in runs),
        "cost_usd": round(sum(float(run.cost_usd) for run in runs), 8),
        "cost_per_success_usd": round(
            sum(float(run.cost_usd) for run in runs) / completed, 8
        )
        if completed
        else 0.0,
        "p50_latency_ms": round(statistics.median(latencies), 1) if latencies else 0.0,
        "p95_latency_ms": round(_percentile(latencies, 95), 1) if latencies else 0.0,
        "tools": {
            name: {
                "calls": stats["calls"],
                "errors": stats["errors"],
                "error_rate": round(stats["errors"] / stats["calls"], 3)
                if stats["calls"]
                else 0.0,
                "avg_latency_ms": stats["avg_latency_ms"],
            }
            for name, stats in tool_stats.items()
        },
        "authorization": data["audit"],
        "denial_reasons": data["denial_reasons"],
        "approvals": data["approvals"],
    }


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
    database: Database,
    out_path: Path,
    *,
    title: str = "Research MCP assistant - quality and cost",
) -> dict[str, Any]:
    data = _collect(database)
    runs: list[Run] = data["runs"]
    summary = _summary(runs, data["tool_stats"], data)

    user_stats: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"runs": 0, "ok": 0, "cost": 0.0, "prompt": 0, "completion": 0}
    )
    for run in runs:
        stats = user_stats[run.user_id or "unknown"]
        stats["runs"] += 1
        stats["ok"] += 1 if run.status == "ok" else 0
        stats["cost"] += float(run.cost_usd)
        stats["prompt"] += int(run.prompt_tokens)
        stats["completion"] += int(run.completion_tokens)

    cost_items = [(user, stats["cost"]) for user, stats in sorted(user_stats.items())]
    tool_items = [(name, stats["calls"]) for name, stats in sorted(data["tool_stats"].items())]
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
            html.escape((iso_z(run.created_at) or "").replace("T", " ")[:19]),
            html.escape(run.user_id or ""),
            html.escape(run.status),
            str(run.steps),
            html.escape(_money(float(run.cost_usd))),
            f"{float(run.latency_ms):.0f} ms",
            html.escape((run.request or "")[:70]),
        ]
        for run in data["recent"]
    ]
    denial_rows = [
        [html.escape(reason), str(count)]
        for reason, count in list(data["denial_reasons"].items())[:10]
    ]
    approval_rows = [
        [html.escape(status), str(count)]
        for status, count in sorted(data["approvals"].items())
    ]
    cards = [
        ("Runs", str(summary["runs"])),
        ("Success rate", f'{summary["success_rate"]:.0%}'),
        ("Tool error rate", f'{summary["tool_error_rate"]:.1%}'),
        ("Cost", _money(summary["cost_usd"])),
        ("Cost / success", _money(summary["cost_per_success_usd"])),
        ("p95 latency", f'{summary["p95_latency_ms"]:.0f} ms'),
        ("Denied actions", str(summary["authorization"]["denied"])),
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
<p class="subtitle">Built from the application database. Scripted-provider runs report estimated usage; see the run traces for model metadata.</p>
<div class="cards">{cards_html}</div>
<div class="grid">
  <div class="panel"><h2>Cost by user</h2>{_bars(cost_items, money=True)}</div>
  <div class="panel"><h2>Tool calls</h2>{_bars(tool_items)}</div>
</div>
<section><h2>Tools</h2>{_table(["Tool", "Calls", "Errors", "Error rate", "Avg latency"], tool_rows)}</section>
<section><h2>Users</h2>{_table(["User", "Runs", "OK", "Tokens", "Cost"], user_rows)}</section>
<section><h2>Authorization</h2>
<p>Allowed: <b>{summary["authorization"]["allowed"]}</b> &nbsp; Denied: <b>{summary["authorization"]["denied"]}</b> &nbsp; Server errors: <b>{summary["authorization"]["error"]}</b></p>
{_table(["Denied reason", "Count"], denial_rows)}
</section>
<section><h2>Approvals</h2>{_table(["Status", "Count"], approval_rows)}</section>
<section><h2>Recent runs</h2>{_table(["Time (UTC)", "User", "Status", "Steps", "Cost", "Latency", "Request"], run_rows)}</section>
</body>
</html>
"""

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(document, encoding="utf-8")
    summary["users"] = len(user_stats)
    summary["output"] = str(out_path)
    return summary

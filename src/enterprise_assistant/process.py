"""Export runs and tool spans as a process event log."""

from __future__ import annotations

import csv
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from sqlalchemy import select

from .db import Database
from .schema import AuditRecord, Run, Span
from .tracing import iso_z

EVENT_LOG_FIELDS = [
    "case_id",
    "activity",
    "timestamp",
    "resource",
    "status",
    "duration_ms",
    "error",
    "case_request",
    "run_status",
    "prompt_tokens",
    "completion_tokens",
    "cost_usd",
]


def build_event_log(database: Database) -> list[dict[str, Any]]:
    """Map persisted runs and tool spans to a case-centric event log."""

    rows: list[dict[str, Any]] = []
    with database.session() as session:
        runs = list(session.scalars(select(Run).order_by(Run.created_at)))
        for run in runs:
            spans = list(
                session.scalars(
                    select(Span)
                    .where(Span.run_id == run.id, Span.kind == "tool")
                    .order_by(Span.started_at, Span.id)
                )
            )
            base = {
                "case_id": run.id,
                "resource": run.user_id,
                "case_request": run.request,
                "run_status": run.status,
                "prompt_tokens": run.prompt_tokens,
                "completion_tokens": run.completion_tokens,
                "cost_usd": run.cost_usd,
            }
            rows.append(
                {
                    **base,
                    "activity": "request_received",
                    "timestamp": iso_z(run.created_at) or "",
                    "status": "ok",
                    "duration_ms": "",
                    "error": "",
                }
            )
            for span in spans:
                attributes = span.attributes or {}
                activity = (
                    f"tool:{span.server}.{span.tool}"
                    if span.server and span.tool
                    else f"tool:{span.name}"
                )
                rows.append(
                    {
                        **base,
                        "activity": activity,
                        "timestamp": iso_z(span.started_at) or "",
                        "status": "ok" if span.status == "ok" else "error",
                        "duration_ms": span.latency_ms,
                        "error": "" if span.status == "ok" else (attributes.get("error") or ""),
                    }
                )
            approval_events = list(
                session.scalars(
                    select(AuditRecord)
                    .where(
                        AuditRecord.trace_id == run.id,
                        AuditRecord.action.like("approval_%"),
                    )
                    .order_by(AuditRecord.ts, AuditRecord.id)
                )
            )
            for event in approval_events:
                rows.append(
                    {
                        **base,
                        "activity": event.action,
                        "timestamp": iso_z(event.ts) or "",
                        "status": "ok" if event.decision == "allowed" else "error",
                        "duration_ms": "",
                        "error": "" if event.decision == "allowed" else (event.reason or ""),
                    }
                )
            rows.append(
                {
                    **base,
                    "activity": "response_sent",
                    "timestamp": iso_z(run.ended_at or run.created_at) or "",
                    "status": run.status,
                    "duration_ms": run.latency_ms,
                    "error": run.error or "",
                }
            )
    rows.sort(key=lambda row: (row["case_id"], row["timestamp"]))
    return rows


def write_event_log(rows: list[dict[str, Any]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=EVENT_LOG_FIELDS)
        writer.writeheader()
        for row in rows:
            writer.writerow({name: row.get(name, "") for name in EVENT_LOG_FIELDS})


def summarize_event_log(rows: list[dict[str, Any]]) -> dict[str, Any]:
    cases: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        cases[row["case_id"]].append(row)

    variants: Counter[tuple[str, ...]] = Counter()
    transitions: Counter[tuple[str, str]] = Counter()
    activities: Counter[str] = Counter()

    for case_rows in cases.values():
        ordered = sorted(case_rows, key=lambda row: row["timestamp"])
        sequence = tuple(row["activity"] for row in ordered)
        variants[sequence] += 1
        activities.update(sequence)
        transitions.update(zip(sequence, sequence[1:], strict=False))

    return {
        "cases": len(cases),
        "activities": dict(activities.most_common()),
        "variants": [
            {"activities": list(sequence), "cases": count}
            for sequence, count in variants.most_common()
        ],
        "top_transitions": [
            {"from": source, "to": target, "count": count}
            for (source, target), count in transitions.most_common(10)
        ],
    }

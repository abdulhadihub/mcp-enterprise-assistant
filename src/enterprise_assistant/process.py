"""Export agent traces as a case-centric event log.

This is the bridge to process intelligence: one assistant run is a case, each
tool invocation is an activity, and the trace id is the case id. The resulting
CSV can be loaded into Celonis, pm4py, ProM or any tool that accepts a
case/activity/timestamp event log.

This is an extension of the reference implementation, not a reproduction of
the original internship dashboard.
"""

from __future__ import annotations

import csv
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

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


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    records: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            records.append(json.loads(line))
    return records


def build_event_log(trace_path: Path) -> list[dict[str, Any]]:
    """Map trace events to a case-centric event log.

    ``run_start`` -> ``request_received``
    each ``tool_result`` -> ``tool:<server>.<tool>``
    ``run_end`` -> ``response_sent`` (status = run status)
    """

    by_case: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for event in _read_jsonl(trace_path):
        trace_id = event.get("trace_id")
        if trace_id:
            by_case[trace_id].append(event)

    rows: list[dict[str, Any]] = []
    for case_id, events in by_case.items():
        events.sort(key=lambda event: event.get("ts", ""))
        start = next((e for e in events if e.get("event") == "run_start"), None)
        end = next((e for e in events if e.get("event") == "run_end"), None)
        user = (start or end or {}).get("user", "")
        base = {
            "case_id": case_id,
            "resource": user,
            "case_request": (start or {}).get("request", ""),
            "run_status": (end or {}).get("status", "incomplete"),
            "prompt_tokens": (end or {}).get("prompt_tokens", 0),
            "completion_tokens": (end or {}).get("completion_tokens", 0),
            "cost_usd": (end or {}).get("cost_usd", 0.0),
        }

        for event in events:
            kind = event.get("event")
            if kind == "run_start":
                rows.append(
                    {
                        **base,
                        "activity": "request_received",
                        "timestamp": event.get("ts", ""),
                        "status": "ok",
                        "duration_ms": "",
                        "error": "",
                    }
                )
            elif kind == "tool_result":
                rows.append(
                    {
                        **base,
                        "activity": f"tool:{event.get('server')}.{event.get('tool')}",
                        "timestamp": event.get("ts", ""),
                        "status": "ok" if event.get("ok") else "error",
                        "duration_ms": event.get("latency_ms", ""),
                        "error": "" if event.get("ok") else (event.get("error") or ""),
                    }
                )
            elif kind == "run_end":
                rows.append(
                    {
                        **base,
                        "activity": "response_sent",
                        "timestamp": event.get("ts", ""),
                        "status": event.get("status", "incomplete"),
                        "duration_ms": "",
                        "error": event.get("error", ""),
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
        transitions.update(zip(sequence, sequence[1:]))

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

"""Append-only JSONL traces and audit records.

The agent writes one trace per run (LLM calls, tool calls, timings, tokens).
The MCP servers write one audit record per tool invocation, including denied
attempts. Both carry the same trace id so they can be joined.
"""

from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def new_trace_id() -> str:
    return uuid.uuid4().hex


class JsonlWriter:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def write(self, record: dict[str, Any]) -> None:
        line = json.dumps(record, default=str, ensure_ascii=False)
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")


class Tracer:
    def __init__(self, path: Path, trace_id: str, user_id: str) -> None:
        self._writer = JsonlWriter(path)
        self.trace_id = trace_id
        self.user_id = user_id

    def emit(self, event: str, **fields: Any) -> None:
        self._writer.write(
            {
                "ts": utc_now(),
                "trace_id": self.trace_id,
                "event": event,
                "user": self.user_id,
                **fields,
            }
        )


class AuditLog:
    def __init__(self, path: Path) -> None:
        self._writer = JsonlWriter(path)

    def write(
        self,
        *,
        user_id: str | None,
        tool: str,
        decision: str,
        reason: str,
        trace_id: str,
        args: dict[str, Any] | None = None,
        latency_ms: float | None = None,
    ) -> None:
        self._writer.write(
            {
                "ts": utc_now(),
                "trace_id": trace_id,
                "user": user_id,
                "tool": tool,
                "decision": decision,
                "reason": reason,
                "args": args or {},
                "latency_ms": latency_ms,
            }
        )

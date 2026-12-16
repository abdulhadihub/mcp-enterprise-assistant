"""Health, readiness and metrics endpoints."""

from __future__ import annotations

import logging

from fastapi import FastAPI
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy import func, select
from starlette.concurrency import run_in_threadpool

from .schema import Approval, AuditRecord, Run, Span
from .services import Services, readiness_check

logger = logging.getLogger(__name__)


def collect_metrics(services: Services) -> dict[str, float]:
    with services.database.session() as session:
        runs_total = int(session.scalar(select(func.count()).select_from(Run)) or 0)
        runs_ok = int(
            session.scalar(
                select(func.count()).select_from(Run).where(Run.status == "ok")
            )
            or 0
        )
        tool_total = int(
            session.scalar(
                select(func.count()).select_from(Span).where(Span.kind == "tool")
            )
            or 0
        )
        tool_errors = int(
            session.scalar(
                select(func.count())
                .select_from(Span)
                .where(Span.kind == "tool", Span.status != "ok")
            )
            or 0
        )
        denied = int(
            session.scalar(
                select(func.count())
                .select_from(AuditRecord)
                .where(AuditRecord.decision == "denied")
            )
            or 0
        )
        allowed = int(
            session.scalar(
                select(func.count())
                .select_from(AuditRecord)
                .where(AuditRecord.decision == "allowed")
            )
            or 0
        )
        approvals_executed = int(
            session.scalar(
                select(func.count())
                .select_from(Approval)
                .where(Approval.status == "executed")
            )
            or 0
        )
        approvals_pending = int(
            session.scalar(
                select(func.count())
                .select_from(Approval)
                .where(Approval.status == "pending")
            )
            or 0
        )
        prompt_tokens = float(session.scalar(select(func.coalesce(func.sum(Run.prompt_tokens), 0))) or 0)
        completion_tokens = float(
            session.scalar(select(func.coalesce(func.sum(Run.completion_tokens), 0))) or 0
        )
        cost = float(session.scalar(select(func.coalesce(func.sum(Run.cost_usd), 0.0))) or 0.0)
    return {
        "runs_recorded": runs_total,
        "runs_succeeded_recorded": runs_ok,
        "tool_calls_recorded": tool_total,
        "tool_calls_failed_recorded": tool_errors,
        "audit_allowed_recorded": allowed,
        "audit_denied_recorded": denied,
        "approvals_executed_recorded": approvals_executed,
        "approvals_pending": approvals_pending,
        "prompt_tokens_recorded": prompt_tokens,
        "completion_tokens_recorded": completion_tokens,
        "cost_usd_recorded": cost,
    }


def render_prometheus(metrics: dict[str, float]) -> str:
    # Counts come from retained rows. Prune can reduce them.
    definitions = {
        "runs_recorded": ("gauge", "Agent runs currently retained."),
        "runs_succeeded_recorded": ("gauge", "Retained runs that succeeded."),
        "tool_calls_recorded": ("gauge", "Retained MCP tool calls."),
        "tool_calls_failed_recorded": ("gauge", "Retained MCP tool calls that returned an error."),
        "audit_allowed_recorded": ("gauge", "Retained allowed audit records."),
        "audit_denied_recorded": ("gauge", "Retained denied audit records."),
        "approvals_executed_recorded": ("gauge", "Approvals confirmed and applied."),
        "approvals_pending": ("gauge", "Approvals waiting for user confirmation."),
        "prompt_tokens_recorded": ("gauge", "Prompt tokens across retained runs."),
        "completion_tokens_recorded": ("gauge", "Completion tokens across retained runs."),
        "cost_usd_recorded": ("gauge", "Estimated model cost in USD across retained runs."),
    }
    lines: list[str] = []
    for name, (kind, help_text) in definitions.items():
        lines.append(f"# HELP assistant_{name} {help_text}")
        lines.append(f"# TYPE assistant_{name} {kind}")
        value = metrics.get(name, 0)
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        lines.append(f"assistant_{name} {value}")
    return "\n".join(lines) + "\n"


def register_ops_routes(app: FastAPI, services: Services) -> None:
    @app.get("/health", include_in_schema=False)
    @app.get("/healthz", include_in_schema=False)
    async def health() -> dict[str, object]:
        return {"status": "ok"}

    @app.get("/readyz", include_in_schema=False)
    async def readyz() -> JSONResponse:
        try:
            missing = await run_in_threadpool(readiness_check, services.database)
        except Exception:
            logger.exception("readiness check failed")
            return JSONResponse({"status": "unavailable"}, status_code=503)
        if missing:
            logger.error("database schema is incomplete", extra={"missing_tables": sorted(missing)})
            return JSONResponse({"status": "unavailable"}, status_code=503)
        return JSONResponse({"status": "ready"})

    @app.get("/metrics", include_in_schema=False)
    async def metrics():
        if not services.settings.metrics_enabled:
            return JSONResponse({"error": "metrics_disabled"}, status_code=404)
        try:
            values = await run_in_threadpool(collect_metrics, services)
        except Exception:
            logger.exception("failed to collect metrics")
            return JSONResponse({"error": "metrics_unavailable"}, status_code=503)
        return PlainTextResponse(render_prometheus(values), media_type="text/plain; version=0.0.4")

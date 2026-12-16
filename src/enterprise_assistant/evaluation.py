"""Run eval cases through the agent and compute metrics."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

from .agent import RunResult, run_agent
from .auth import mint_token
from .config import Settings
from .db import Database
from .directory import Directory
from .llm import LLMProvider
from .schema import Approval, AuditRecord, FundingOpportunity
from .tracing import AuditLog, iso_z, utc_now

ProviderFactory = Callable[[dict[str, Any]], LLMProvider]


@dataclass
class CaseResult:
    case_id: str
    user: str
    status: str
    answer: str
    expected_tools: list[str]
    actual_tools: list[str]
    tool_precision: float
    tool_recall: float
    tool_f1: float
    answer_ok: bool
    trace_id: str
    steps: int
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float
    latency_ms: float
    denials: int
    answer_expected_denial: bool
    pending_approvals: int
    expected_pending_approvals: int
    stage_checks_total: int
    stage_checks_passed: int
    error: str | None = None


def load_cases(path: Path) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            cases.append(json.loads(line))
    return cases


def _answer_ok(case: dict[str, Any], answer: str) -> bool:
    text = answer.lower()
    must_have = [s.lower() for s in case.get("expected_answer_contains", [])]
    any_of = [s.lower() for s in case.get("expected_answer_contains_any", [])]
    if must_have and not all(s in text for s in must_have):
        return False
    if any_of and not any(s in text for s in any_of):
        return False
    must_not = [s.lower() for s in case.get("expected_answer_not_contains", [])]
    if must_not and any(s in text for s in must_not):
        return False
    return True


def _tool_scores(expected: list[str], actual: list[str]) -> tuple[float, float, float]:
    expected_counts = Counter(expected)
    actual_counts = Counter(actual)
    matched = sum(min(expected_counts[name], actual_counts[name]) for name in expected_counts)
    expected_total = sum(expected_counts.values())
    actual_total = sum(actual_counts.values())
    precision = matched / actual_total if actual_total else (1.0 if expected_total == 0 else 0.0)
    recall = matched / expected_total if expected_total else (1.0 if actual_total == 0 else 0.0)
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return round(precision, 3), round(recall, 3), round(f1, 3)


def _trace_counts(database: Database, trace_id: str) -> tuple[int, int]:
    with database.session() as session:
        denials = int(
            session.scalar(
                select(func.count())
                .select_from(AuditRecord)
                .where(
                    AuditRecord.trace_id == trace_id,
                    AuditRecord.decision == "denied",
                )
            )
            or 0
        )
        pending = int(
            session.scalar(
                select(func.count())
                .select_from(Approval)
                .where(
                    Approval.trace_id == trace_id,
                    Approval.status == "pending",
                )
            )
            or 0
        )
    return denials, pending


def _check_funding_stages(database: Database, expected: dict[str, str]) -> tuple[int, int]:
    if not expected:
        return 0, 0
    passed = 0
    with database.session() as session:
        for funding_opportunity_id, stage in expected.items():
            funding = session.get(FundingOpportunity, funding_opportunity_id)
            if funding is not None and funding.stage == stage:
                passed += 1
    return len(expected), passed


async def run_evaluation(
    *,
    settings: Settings,
    database: Database,
    audit: AuditLog,
    cases: list[dict[str, Any]],
    provider_factory: ProviderFactory,
) -> dict[str, Any]:
    directory = Directory(database)
    results: list[CaseResult] = []

    for case in cases:
        user = directory.get(case["user"])
        token = mint_token(user, settings)
        provider = provider_factory(case)
        run: RunResult = await run_agent(
            settings=settings,
            database=database,
            audit=audit,
            user=user,
            token=token,
            request=case["request"],
            provider=provider,
        )

        actual_tools = [record.name for record in run.tool_calls]
        precision, recall, f1 = _tool_scores(case.get("expected_tools", []), actual_tools)
        denials, pending = _trace_counts(database, run.trace_id)
        stages_total, stages_passed = _check_funding_stages(
            database, case.get("expected_funding_stages", {})
        )
        results.append(
            CaseResult(
                case_id=case["id"],
                user=case["user"],
                status=run.status,
                answer=run.answer,
                expected_tools=list(case.get("expected_tools", [])),
                actual_tools=actual_tools,
                tool_precision=precision,
                tool_recall=recall,
                tool_f1=f1,
                answer_ok=_answer_ok(case, run.answer),
                trace_id=run.trace_id,
                steps=run.steps,
                prompt_tokens=run.prompt_tokens,
                completion_tokens=run.completion_tokens,
                cost_usd=run.cost_usd,
                latency_ms=run.latency_ms,
                denials=denials,
                answer_expected_denial=bool(case.get("expect_denial", False)),
                pending_approvals=pending,
                expected_pending_approvals=int(case.get("expect_pending_approvals", 0)),
                stage_checks_total=stages_total,
                stage_checks_passed=stages_passed,
                error=run.error,
            )
        )

    total = len(results)
    summary = {
        "cases": total,
        "completed": sum(1 for r in results if r.status == "ok"),
        "answer_ok_rate": round(sum(1 for r in results if r.answer_ok) / total, 3) if total else 0.0,
        "mean_tool_f1": round(sum(r.tool_f1 for r in results) / total, 3) if total else 0.0,
        "expected_denial_cases": sum(1 for r in results if r.answer_expected_denial),
        "expected_denials_observed": sum(
            1 for r in results if r.answer_expected_denial and r.denials > 0
        ),
        "unexpected_denials": sum(
            1 for r in results if not r.answer_expected_denial and r.denials > 0
        ),
        "pending_approval_cases": sum(
            1 for r in results if r.expected_pending_approvals > 0
        ),
        "pending_approval_cases_ok": sum(
            1
            for r in results
            if r.expected_pending_approvals > 0
            and r.pending_approvals == r.expected_pending_approvals
        ),
        "stage_checks_total": sum(r.stage_checks_total for r in results),
        "stage_checks_passed": sum(r.stage_checks_passed for r in results),
        "prompt_tokens": sum(r.prompt_tokens for r in results),
        "completion_tokens": sum(r.completion_tokens for r in results),
        "cost_usd": round(sum(r.cost_usd for r in results), 8),
        "generated_at": iso_z(utc_now()),
    }
    return {"summary": summary, "results": [asdict(r) for r in results]}


def write_evaluation(payload: dict[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

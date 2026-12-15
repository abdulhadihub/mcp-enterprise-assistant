"""Run the eval dataset through the agent and compute simple metrics.

The dataset is a JSONL file of cases. Each case defines a user, a request, the
expected tool calls and expected answer content. With the scripted provider the
plan is replayed (a plumbing regression test). With a live provider the metrics
measure the real model's ability to choose tools and answer.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable

from .agent import RunResult, run_agent
from .auth import load_users, mint_token
from .config import Settings
from .llm import LLMProvider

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


def _denials_for(trace_id: str, audit_path: Path) -> int:
    if not audit_path.exists():
        return 0
    count = 0
    for line in audit_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        if record.get("trace_id") == trace_id and record.get("decision") == "denied":
            count += 1
    return count


async def run_evaluation(
    *,
    settings: Settings,
    cases: list[dict[str, Any]],
    provider_factory: ProviderFactory,
) -> dict[str, Any]:
    users = load_users(settings.users_path)
    results: list[CaseResult] = []

    for case in cases:
        user = users[case["user"]]
        token = mint_token(user, settings)
        provider = provider_factory(case)
        run: RunResult = await run_agent(
            settings=settings,
            user=user,
            token=token,
            request=case["request"],
            provider=provider,
        )

        actual_tools = [record.name for record in run.tool_calls]
        precision, recall, f1 = _tool_scores(case.get("expected_tools", []), actual_tools)
        denials = _denials_for(run.trace_id, settings.audit_path)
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
        "prompt_tokens": sum(r.prompt_tokens for r in results),
        "completion_tokens": sum(r.completion_tokens for r in results),
        "cost_usd": round(sum(r.cost_usd for r in results), 8),
    }
    return {"summary": summary, "results": [asdict(r) for r in results]}


def write_evaluation(payload: dict[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

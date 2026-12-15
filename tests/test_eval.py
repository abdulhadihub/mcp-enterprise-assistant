from __future__ import annotations

import pytest

from enterprise_assistant.config import load_settings
from enterprise_assistant.evaluation import load_cases, run_evaluation
from enterprise_assistant.llm import ScriptedProvider, steps_from_plan


@pytest.mark.asyncio
async def test_eval_harness_passes_on_the_scripted_plans(live):
    cases = load_cases(load_settings().repo_root / "eval" / "cases.jsonl")
    payload = await run_evaluation(
        settings=live,
        cases=cases,
        provider_factory=lambda case: ScriptedProvider(steps_from_plan(case["plan"])),
    )

    summary = payload["summary"]
    assert summary["cases"] == len(cases)
    assert summary["completed"] == len(cases)
    assert summary["answer_ok_rate"] == 1.0
    assert summary["mean_tool_f1"] == 1.0
    assert summary["expected_denial_cases"] == summary["expected_denials_observed"]
    assert summary["unexpected_denials"] == 0

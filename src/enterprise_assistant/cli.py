"""Command line entry points.

    python -m enterprise_assistant.cli demo       # offline, deterministic
    python -m enterprise_assistant.cli eval       # metrics over eval/cases.jsonl
    python -m enterprise_assistant.cli ask ...    # live model
    python -m enterprise_assistant.cli report     # rebuild the dashboard
    python -m enterprise_assistant.cli mint-token --user u_alice
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterator

from .agent import RunResult, run_agent
from .auth import load_users, mint_token
from .config import Settings, load_settings
from .evaluation import load_cases, run_evaluation, write_evaluation
from .llm import LLMProvider, ScriptedProvider, steps_from_plan
from .local_server import run_local_server
from .process import build_event_log, summarize_event_log, write_event_log
from .providers import OpenAICompatibleProvider
from .report import build_report


def _cases_path(settings: Settings) -> Path:
    return settings.repo_root / "eval" / "cases.jsonl"


@contextmanager
def _server(settings: Settings, base_url: str | None, *, serve: bool) -> Iterator[Settings]:
    if base_url or not serve:
        yield replace(settings, mcp_base_url=base_url or settings.mcp_base_url)
        return
    with run_local_server(settings) as url:
        yield replace(settings, mcp_base_url=url)


def _print_run(case_id: str, user_id: str, request: str, run: RunResult) -> None:
    print(
        f"\n[{case_id}] user={user_id} status={run.status} "
        f"steps={run.steps} trace={run.trace_id[:8]}"
    )
    print(f"  request: {request}".rstrip())
    for record in run.tool_calls:
        marker = "ok" if record.ok else "ERR"
        detail = f" ({record.error})" if record.error else ""
        print(f"  tool {record.name} {json.dumps(record.arguments)}: {marker}{detail}")
    print(f"  answer: {run.answer}")


async def _run_demo(settings: Settings, cases: list[dict[str, Any]]) -> list[RunResult]:
    users = load_users(settings.users_path)
    runs: list[RunResult] = []
    for case in cases:
        user = users[case["user"]]
        provider = ScriptedProvider(steps_from_plan(case.get("plan", [])))
        run = await run_agent(
            settings=settings,
            user=user,
            token=mint_token(user, settings),
            request=case["request"],
            provider=provider,
        )
        runs.append(run)
        _print_run(case["id"], user.id, case["request"], run)
    return runs


def _build_dashboard(settings: Settings) -> dict[str, Any]:
    summary = build_report(
        trace_path=settings.trace_path,
        audit_path=settings.audit_path,
        out_path=settings.runs_dir / "dashboard.html",
    )
    (settings.runs_dir / "summary.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )
    return summary


def cmd_demo(args: argparse.Namespace) -> int:
    settings = load_settings()
    cases = load_cases(_cases_path(settings))
    print("Provider: scripted (deterministic replay for the demo; not a model-quality run).")
    with _server(settings, args.base_url, serve=not args.no_serve) as active:
        asyncio.run(_run_demo(active, cases))
    summary = _build_dashboard(active)
    print(
        f"\nDashboard: {summary['output']}\n"
        f"Runs: {summary['runs']}  success: {summary['success_rate']:.0%}  "
        f"tool errors: {summary['tool_error_rate']:.1%}  cost: ${summary['cost_usd']:.6f}"
    )
    return 0


def cmd_eval(args: argparse.Namespace) -> int:
    settings = load_settings()
    cases = load_cases(_cases_path(settings))
    if args.provider == "openai":
        live = OpenAICompatibleProvider(settings)
        factory = lambda case: live  # noqa: E731
    else:
        factory = lambda case: ScriptedProvider(  # noqa: E731
            steps_from_plan(case.get("plan", []))
        )

    with _server(settings, None, serve=True) as active:
        payload = asyncio.run(
            run_evaluation(settings=active, cases=cases, provider_factory=factory)
        )

    out = active.runs_dir / "eval.json"
    write_evaluation(payload, out)
    print(
        f"{'case':32} {'status':8} {'toolF1':>6} {'answer':>6} {'denials':>7}  tokens"
    )
    for result in payload["results"]:
        print(
            f"{result['case_id']:32} {result['status']:8} {result['tool_f1']:>6.2f} "
            f"{'yes' if result['answer_ok'] else 'no':>6} {result['denials']:>7}  "
            f"{result['prompt_tokens'] + result['completion_tokens']}"
        )
    summary = payload["summary"]
    print(
        f"\nsummary: cases={summary['cases']} completed={summary['completed']} "
        f"answer_ok={summary['answer_ok_rate']:.0%} mean_tool_f1={summary['mean_tool_f1']:.2f} "
        f"cost=${summary['cost_usd']:.6f}"
    )
    print(f"wrote {out}")
    return 0


def cmd_ask(args: argparse.Namespace) -> int:
    settings = load_settings()
    users = load_users(settings.users_path)
    if args.user not in users:
        print(f"unknown user {args.user!r}; known: {', '.join(sorted(users))}", file=sys.stderr)
        return 2
    user = users[args.user]
    try:
        provider: LLMProvider = OpenAICompatibleProvider(settings)
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    with _server(settings, args.base_url, serve=not args.no_serve) as active:
        run = asyncio.run(
            run_agent(
                settings=active,
                user=user,
                token=mint_token(user, active),
                request=args.request,
                provider=provider,
            )
        )
    _print_run("ask", user.id, args.request, run)
    if run.error:
        print(f"  error: {run.error}", file=sys.stderr)
        return 1
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    settings = load_settings()
    summary = _build_dashboard(settings)
    print(json.dumps(summary, indent=2))
    return 0


def cmd_process_log(args: argparse.Namespace) -> int:
    settings = load_settings()
    rows = build_event_log(settings.trace_path)
    if not rows:
        print("No traces found. Run `demo` or `eval` first.", file=sys.stderr)
        return 1

    out = settings.runs_dir / "process_event_log.csv"
    write_event_log(rows, out)
    summary = summarize_event_log(rows)
    (settings.runs_dir / "process_summary.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )

    print(f"Wrote {out}")
    print(
        f"Cases: {summary['cases']}  Activities: {len(summary['activities'])}  "
        f"Variants: {len(summary['variants'])}"
    )
    print("\nTop transitions:")
    for transition in summary["top_transitions"][:8]:
        print(
            f"  {transition['from']} -> {transition['to']}: {transition['count']}"
        )
    print("\nVariants:")
    for variant in summary["variants"][:8]:
        print(f"  {variant['cases']}x  {' -> '.join(variant['activities'])}")
    return 0


def cmd_mint_token(args: argparse.Namespace) -> int:
    settings = load_settings()
    users = load_users(settings.users_path)
    if args.user not in users:
        print(f"unknown user {args.user!r}; known: {', '.join(sorted(users))}", file=sys.stderr)
        return 2
    print(mint_token(users[args.user], settings, ttl_minutes=args.ttl))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="enterprise_assistant",
        description="Sanitized MCP assistant reference implementation.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    demo = sub.add_parser("demo", help="Run the offline scenarios and build the dashboard.")
    demo.add_argument("--base-url", help="Use an already running server instead of starting one.")
    demo.add_argument(
        "--no-serve", action="store_true", help="Do not start a server (requires --base-url)."
    )
    demo.set_defaults(func=cmd_demo)

    ev = sub.add_parser("eval", help="Run eval/cases.jsonl and write metrics.")
    ev.add_argument("--provider", choices=["scripted", "openai"], default="scripted")
    ev.set_defaults(func=cmd_eval)

    ask = sub.add_parser("ask", help="Run one request with a live model.")
    ask.add_argument("--user", required=True, help="User id, e.g. u_alice")
    ask.add_argument("--request", required=True, help="The user's request")
    ask.add_argument("--base-url", help="Use an already running server instead of starting one.")
    ask.add_argument(
        "--no-serve", action="store_true", help="Do not start a server (requires --base-url)."
    )
    ask.set_defaults(func=cmd_ask)

    report = sub.add_parser("report", help="Rebuild runs/dashboard.html from traces.")
    report.set_defaults(func=cmd_report)

    process = sub.add_parser(
        "process-log",
        help="Export traces as a case-centric event log (CSV) plus variant summary.",
    )
    process.set_defaults(func=cmd_process_log)

    token = sub.add_parser("mint-token", help="Print a demo JWT for a user.")
    token.add_argument("--user", required=True)
    token.add_argument("--ttl", type=int, default=60, help="Lifetime in minutes")
    token.set_defaults(func=cmd_mint_token)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())

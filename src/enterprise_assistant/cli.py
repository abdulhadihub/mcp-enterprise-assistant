"""Command line tools for demo, eval, admin and operations."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from .agent import AgentInputError, RunResult, run_agent
from .auth import AuthError, mint_token
from .config import ConfigError, Settings, load_settings
from .db import DatabaseError
from .directory import (
    Directory,
    DirectoryError,
    DuplicateExternalId,
    GroupNotFound,
    UserNotFound,
)
from .evaluation import load_cases, run_evaluation, write_evaluation
from .llm import LLMNotConfigured, LLMProvider, ScriptedProvider, steps_from_plan
from .local_server import run_local_server
from .logging_config import configure_logging
from .process import build_event_log, summarize_event_log, write_event_log
from .providers import build_provider
from .report import build_report
from .seed import seed_database
from .services import Services, build_services
from .tracing import AuditError, prune_data

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2


def _settings() -> Settings:
    settings = load_settings()
    configure_logging(settings.log_level, settings.log_json)
    return settings


_CLI_ACTOR = "cli-admin"


def _audit_cli(
    services: Services,
    *,
    action: str,
    resource_type: str | None = None,
    resource_id: str | None = None,
    args: dict[str, Any] | None = None,
    reason: str = "cli",
) -> None:
    """Record an administrator CLI action (the actor is the local operator)."""

    services.audit.record(
        action=action,
        decision="allowed",
        reason=reason,
        user_id="cli-admin",
        resource_type=resource_type,
        resource_id=resource_id,
        args=args or {},
    )


def _cases_path(settings: Settings) -> Path:
    return settings.repo_root / "eval" / "cases.jsonl"


def _isolated_settings(settings: Settings, name: str) -> Settings:
    """A fresh SQLite database under runs/ for deterministic demo/eval runs."""

    runs_dir = settings.runs_dir.resolve()
    runs_dir.mkdir(parents=True, exist_ok=True)
    db_path = (runs_dir / f"{name}.db").resolve()
    if db_path.parent != runs_dir:
        raise RuntimeError("refusing to use a database outside the runs directory")
    for suffix in ("", "-wal", "-shm"):
        candidate = Path(str(db_path) + suffix)
        if candidate.exists():
            candidate.unlink()
    return replace(
        settings,
        database_url=f"sqlite:///{db_path}",
        seed_on_empty=True,
        auto_create_schema=True,
    )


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
    if run.answer:
        print(f"  answer: {run.answer}")
    if run.error:
        print(f"  error: {run.error}")


def _build_dashboard(services: Services, filename: str = "dashboard.html") -> dict[str, Any]:

    summary = build_report(
        services.database,
        services.settings.runs_dir / filename,
    )
    (services.settings.runs_dir / "summary.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )
    return summary


async def _run_cases(
    services: Services,
    cases: list[dict[str, Any]],
    *,
    provider_factory,
) -> list[RunResult]:
    directory = Directory(services.database)
    runs: list[RunResult] = []
    for case in cases:
        user = directory.get(case["user"])
        run = await run_agent(
            settings=services.settings,
            database=services.database,
            audit=services.audit,
            user=user,
            token=mint_token(user, services.settings),
            request=case["request"],
            provider=provider_factory(case),
        )
        runs.append(run)
        _print_run(case["id"], user.id, case["request"], run)
    return runs


def cmd_demo(args: argparse.Namespace) -> int:
    settings = _settings()
    if settings.environment == "production":
        print("demo is a deterministic development command; it is disabled in production", file=sys.stderr)
        return EXIT_USAGE
    if settings.auth_mode != "dev":
        print("demo uses development tokens; set ASSISTANT_AUTH_MODE=dev", file=sys.stderr)
        return EXIT_USAGE
    settings = _isolated_settings(settings, "demo")
    cases = load_cases(_cases_path(settings))
    services = build_services(settings)
    print("Provider: scripted (deterministic replay for the demo; not a model-quality run).")
    with _server(settings, args.base_url, serve=not args.no_serve) as active:
        active_services = replace_services(services, active)
        asyncio.run(
            _run_cases(
                active_services,
                cases,
                provider_factory=lambda case: ScriptedProvider(
                    steps_from_plan(case.get("plan", []))
                ),
            )
        )
    summary = _build_dashboard(active_services, "dashboard.html")
    print(
        f"\nDashboard: {summary['output']}\n"
        f"Runs: {summary['runs']}  success: {summary['success_rate']:.0%}  "
        f"tool errors: {summary['tool_error_rate']:.1%}  cost: ${summary['cost_usd']:.6f}"
    )
    return EXIT_OK


def replace_services(services: Services, settings: Settings) -> Services:
    """Return services bound to updated settings but the same database/handles."""

    return Services(
        settings=settings,
        database=services.database,
        auth=services.auth,
        audit=services.audit,
        crm=services.crm,
        sharepoint=services.sharepoint,
        limiter=services.limiter,
    )


def cmd_eval(args: argparse.Namespace) -> int:
    settings = _settings()
    if settings.environment == "production":
        print("eval is a development command; it is disabled in production", file=sys.stderr)
        return EXIT_USAGE
    if settings.auth_mode != "dev":
        print("eval uses development tokens; set ASSISTANT_AUTH_MODE=dev", file=sys.stderr)
        return EXIT_USAGE
    settings = _isolated_settings(settings, "eval")
    services = build_services(settings)

    if args.provider == "scripted":
        factory = lambda case: ScriptedProvider(steps_from_plan(case.get("plan", [])))  # noqa: E731
    else:
        try:
            provider = build_provider(settings)
        except LLMNotConfigured as exc:
            print(str(exc), file=sys.stderr)
            return EXIT_USAGE
        factory = lambda case: provider  # noqa: E731

    with _server(settings, None, serve=True) as active:
        payload = asyncio.run(
            run_evaluation(
                settings=active,
                database=services.database,
                audit=services.audit,
                cases=load_cases(_cases_path(settings)),
                provider_factory=factory,
            )
        )

    out = settings.runs_dir / "eval.json"
    write_evaluation(payload, out)
    print(f"{'case':34} {'status':10} {'toolF1':>6} {'answer':>6} {'denials':>7} {'pending':>7}  tokens")
    for result in payload["results"]:
        print(
            f"{result['case_id']:34} {result['status']:10} {result['tool_f1']:>6.2f} "
            f"{'yes' if result['answer_ok'] else 'no':>6} {result['denials']:>7} "
            f"{result['pending_approvals']:>7}  "
            f"{result['prompt_tokens'] + result['completion_tokens']}"
        )
    summary = payload["summary"]
    print(
        f"\nsummary: cases={summary['cases']} completed={summary['completed']} "
        f"answer_ok={summary['answer_ok_rate']:.0%} mean_tool_f1={summary['mean_tool_f1']:.2f} "
        f"expected_denials={summary['expected_denials_observed']}/{summary['expected_denial_cases']} "
        f"unexpected_denials={summary['unexpected_denials']} "
        f"approvals={summary['pending_approval_cases_ok']}/{summary['pending_approval_cases']} "
        f"stages={summary['stage_checks_passed']}/{summary['stage_checks_total']} "
        f"cost=${summary['cost_usd']:.6f}"
    )
    print(f"wrote {out}")
    ok = (
        summary["completed"] == summary["cases"]
        and summary["unexpected_denials"] == 0
        and summary["pending_approval_cases_ok"] == summary["pending_approval_cases"]
        and summary["stage_checks_passed"] == summary["stage_checks_total"]
    )
    return EXIT_OK if ok else EXIT_ERROR


def _print_pending_approvals(services: Services, trace_id: str) -> None:
    pending = services.approvals.pending_for_run(trace_id)
    for approval in pending:
        print(
            f"  pending approval {approval['id']}: {approval['funding_opportunity_id']} "
            f"{approval['previous_stage']} -> {approval['proposed_stage']} "
            f"(expires {approval['expires_at']})"
        )


def cmd_ask(args: argparse.Namespace) -> int:
    settings = _settings()
    services = build_services(settings)
    if args.token:
        try:
            user = services.auth.authenticate(args.token)
        except AuthError as exc:
            print(f"invalid token: {exc}", file=sys.stderr)
            return EXIT_USAGE
        token = args.token
    elif args.user:
        if settings.auth_mode != "dev":
            print("--user requires dev auth; pass --token for OIDC", file=sys.stderr)
            return EXIT_USAGE
        try:
            user = Directory(services.database).get(args.user)
        except UserNotFound:
            print(f"unknown user {args.user!r}", file=sys.stderr)
            return EXIT_USAGE
        token = mint_token(user, settings)
    else:
        print("pass --user (dev) or --token (OIDC)", file=sys.stderr)
        return EXIT_USAGE

    if args.provider and args.provider != settings.llm_provider:
        if args.provider == "deepseek":
            import os

            settings = replace(
                settings,
                llm_provider="deepseek",
                openai_base_url=settings.openai_base_url
                or os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
                openai_api_key=settings.openai_api_key or os.environ.get("DEEPSEEK_API_KEY"),
                model=(
                    "deepseek-chat"
                    if "ASSISTANT_MODEL" not in os.environ
                    and settings.model == "gpt-4o-mini"
                    else settings.model
                ),
            )
        else:
            settings = replace(settings, llm_provider=args.provider)
        services = replace_services(services, settings)
    try:
        provider: LLMProvider = build_provider(settings)
    except LLMNotConfigured as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_USAGE
    except AuditError as exc:
        print(f"audit error: {exc}", file=sys.stderr)
        return EXIT_ERROR

    with _server(settings, args.base_url, serve=not args.no_serve) as active:
        active_services = replace_services(services, active)
        try:
            run = asyncio.run(
                run_agent(
                    settings=active,
                    database=services.database,
                    audit=services.audit,
                    user=user,
                    token=token,
                    request=args.request,
                    provider=provider,
                )
            )
        except AgentInputError as exc:
            print(str(exc), file=sys.stderr)
            return EXIT_USAGE
    if args.json:
        print(json.dumps(asdict(run), indent=2))
    else:
        _print_run("ask", user.id, args.request, run)
        _print_pending_approvals(active_services, run.trace_id)
    return EXIT_ERROR if run.status == "error" else EXIT_OK


def cmd_report(args: argparse.Namespace) -> int:
    settings = _settings()
    services = build_services(settings)
    summary = _build_dashboard(services)
    print(json.dumps(summary, indent=2))
    return EXIT_OK


def cmd_process_log(args: argparse.Namespace) -> int:
    settings = _settings()
    services = build_services(settings)
    rows = build_event_log(services.database)
    if not rows:
        print("No runs found. Run `demo`, `eval` or `ask` first.", file=sys.stderr)
        return EXIT_ERROR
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
        print(f"  {transition['from']} -> {transition['to']}: {transition['count']}")
    print("\nVariants:")
    for variant in summary["variants"][:8]:
        print(f"  {variant['cases']}x  {' -> '.join(variant['activities'])}")
    return EXIT_OK


def cmd_seed(args: argparse.Namespace) -> int:
    settings = _settings()
    if args.reset and settings.environment == "production":
        print("--reset is disabled in production", file=sys.stderr)
        return EXIT_USAGE
    services = build_services(settings, seed=False)
    counts = seed_database(services.database, settings, reset=args.reset)
    _audit_cli(
        services,
        action="seed_reset" if args.reset else "seed",
        resource_type="tenant",
        args=counts,
    )
    print(json.dumps(counts, indent=2))
    return EXIT_OK


def cmd_migrate(args: argparse.Namespace) -> int:
    settings = _settings()
    try:
        from .migrations import upgrade_database
    except Exception as exc:  # pragma: no cover - optional alembic dependency
        print(f"migrations are unavailable: {exc}", file=sys.stderr)
        return EXIT_ERROR
    upgrade_database(settings.database_url)
    print("database migrated to head")
    return EXIT_OK


def cmd_mint_token(args: argparse.Namespace) -> int:
    settings = _settings()
    if settings.auth_mode != "dev":
        print("mint-token is only available in dev auth mode", file=sys.stderr)
        return EXIT_USAGE
    services = build_services(settings)
    user = Directory(services.database).get(args.user)
    print(mint_token(user, settings, ttl_minutes=args.ttl))
    return EXIT_OK


def cmd_prune(args: argparse.Namespace) -> int:
    settings = _settings()
    services = build_services(settings, seed=False)
    counts = prune_data(
        services.database,
        trace_retention_days=args.trace_days if args.trace_days is not None else settings.trace_retention_days,
        audit_retention_days=args.audit_days if args.audit_days is not None else settings.audit_retention_days,
    )
    _audit_cli(services, action="prune", resource_type="maintenance", args=counts)
    print(json.dumps(counts, indent=2))
    return EXIT_OK




def _csv(value: str | None) -> list[str]:
    if not value:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


def cmd_users(args: argparse.Namespace) -> int:
    settings = _settings()
    services = build_services(settings)
    directory = Directory(services.database)
    if args.users_command == "list":
        for user in directory.list_users():
            print(
                f"{user.id:16} {user.name:24} roles={','.join(sorted(user.roles)) or '-':24} "
                f"groups={','.join(sorted(user.groups)) or '-'} active={user.active}"
            )
        return EXIT_OK
    if args.users_command == "create":
        try:
            user = directory.create_user(
                id=args.id,
                external_id=args.external_id,
                name=args.name,
                email=args.email,
                roles=_csv(args.roles),
                groups=_csv(args.groups),
                active=not args.inactive,
                audit=services.audit,
                actor_id=_CLI_ACTOR,
            )
        except DirectoryError as exc:
            print(str(exc), file=sys.stderr)
            return EXIT_USAGE
        print(json.dumps(asdict(user), default=list, indent=2))
        return EXIT_OK
    if args.users_command == "update":
        try:
            user = directory.update_user(
                args.id,
                name=args.name,
                email=args.email,
                roles=_csv(args.roles) if args.roles is not None else None,
                groups=_csv(args.groups) if args.groups is not None else None,
                external_id=args.external_id,
                active=(False if args.deactivate else True if args.activate else None),
                audit=services.audit,
                actor_id=_CLI_ACTOR,
            )
        except UserNotFound:
            print(f"unknown user {args.id!r}", file=sys.stderr)
            return EXIT_USAGE
        except GroupNotFound as exc:
            print(f"unknown group {exc}", file=sys.stderr)
            return EXIT_USAGE
        except DuplicateExternalId as exc:
            print(str(exc), file=sys.stderr)
            return EXIT_USAGE
        print(json.dumps(asdict(user), default=list, indent=2))
        return EXIT_OK
    return EXIT_USAGE


def cmd_groups(args: argparse.Namespace) -> int:
    settings = _settings()
    services = build_services(settings)
    directory = Directory(services.database)
    if args.groups_command == "list":
        print(json.dumps(directory.list_groups(), indent=2))
        return EXIT_OK
    if args.groups_command == "create":
        try:
            group = directory.create_group(
                id=args.id,
                name=args.name,
                description=args.description,
                audit=services.audit,
                actor_id=_CLI_ACTOR,
            )
        except DirectoryError as exc:
            print(str(exc), file=sys.stderr)
            return EXIT_USAGE
        print(json.dumps(group, indent=2))
        return EXIT_OK
    if args.groups_command in {"add-member", "remove-member"}:
        try:
            if args.groups_command == "add-member":
                changed = directory.add_group_member(
                    args.group,
                    args.user,
                    audit=services.audit,
                    actor_id=_CLI_ACTOR,
                )
            else:
                changed = directory.remove_group_member(
                    args.group,
                    args.user,
                    audit=services.audit,
                    actor_id=_CLI_ACTOR,
                )
        except (GroupNotFound, UserNotFound) as exc:
            print(f"not found: {exc}", file=sys.stderr)
            return EXIT_USAGE
        print(json.dumps({"group": args.group, "user": args.user, "changed": changed}))
        return EXIT_OK
    return EXIT_USAGE


def cmd_acl(args: argparse.Namespace) -> int:
    settings = _settings()
    services = build_services(settings)
    from .crm import NotFound
    from .sharepoint import UnknownPrincipal

    try:
        if args.acl_command == "list":
            acl = services.sharepoint.list_acl(args.document)
            print(json.dumps({"document": args.document, "acl": acl}, indent=2))
            return EXIT_OK
        if args.acl_command == "grant":
            changed = services.sharepoint.grant_access(
                args.document,
                args.principal,
                audit=services.audit,
                actor_id=_CLI_ACTOR,
            )
            print(json.dumps({"document": args.document, "principal": args.principal, "changed": changed}))
            return EXIT_OK
        if args.acl_command == "revoke":
            changed = services.sharepoint.revoke_access(
                args.document,
                args.principal,
                audit=services.audit,
                actor_id=_CLI_ACTOR,
            )
            print(json.dumps({"document": args.document, "principal": args.principal, "changed": changed}))
            return EXIT_OK
    except NotFound:
        print("document not found", file=sys.stderr)
        return EXIT_USAGE
    except (UnknownPrincipal, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_USAGE
    return EXIT_USAGE


def cmd_approvals(args: argparse.Namespace) -> int:
    settings = _settings()
    services = build_services(settings)
    directory = Directory(services.database)
    if args.approvals_command == "list":
        try:
            user = directory.get(args.user)
        except UserNotFound:
            print(f"unknown user {args.user!r}", file=sys.stderr)
            return EXIT_USAGE
        print(json.dumps(services.approvals.list_for_user(user, status=args.status), indent=2))
        return EXIT_OK
    try:
        user = directory.get(args.user)
    except UserNotFound:
        print(f"unknown user {args.user!r}", file=sys.stderr)
        return EXIT_USAGE
    from .approvals import (
        ApprovalConflict,
        ApprovalForbidden,
        ApprovalNotFound,
        ApprovalStateError,
    )
    try:
        if args.approvals_command == "approve":
            result = services.approvals.approve(user, args.id)
        else:
            result = services.approvals.reject(user, args.id, reason=args.reason or "")
    except ApprovalNotFound:
        print("approval not found", file=sys.stderr)
        return EXIT_USAGE
    except ApprovalForbidden as exc:
        print(f"forbidden: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except ApprovalConflict as exc:
        print(f"conflict: {exc.reason}", file=sys.stderr)
        return EXIT_USAGE
    except ApprovalStateError as exc:
        print(f"approval state: {exc.status}", file=sys.stderr)
        return EXIT_USAGE
    print(json.dumps(result, indent=2))
    return EXIT_OK




def _add_server_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--base-url", help="Use an already running server instead of starting one.")
    parser.add_argument(
        "--no-serve", action="store_true", help="Do not start a server (requires --base-url)."
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="enterprise_assistant",
        description="Research MCP assistant (CRM and documents via MCP).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    demo = sub.add_parser("demo", help="Run the deterministic regression demo and build the dashboard.")
    _add_server_options(demo)
    demo.set_defaults(func=cmd_demo)

    ev = sub.add_parser("eval", help="Run eval/cases.jsonl and write metrics.")
    ev.add_argument("--provider", choices=["scripted", "live", "openai"], default="scripted")
    ev.set_defaults(func=cmd_eval)

    ask = sub.add_parser("ask", help="Run one request with a live model.")
    ask.add_argument("--user", help="User id in dev auth mode, e.g. u_alice")
    ask.add_argument("--token", help="Bearer token (required for OIDC mode)")
    ask.add_argument("--request", required=True, help="The user's request")
    ask.add_argument("--provider", choices=["openai", "deepseek"], help="Override the provider family")
    _add_server_options(ask)
    ask.add_argument("--json", action="store_true", help="Print the run as JSON")
    ask.set_defaults(func=cmd_ask)

    report = sub.add_parser("report", help="Rebuild runs/dashboard.html from the database.")
    report.set_defaults(func=cmd_report)

    process = sub.add_parser(
        "process-log",
        help="Export runs/tool spans as a case-centric event log (CSV) plus variant summary.",
    )
    process.set_defaults(func=cmd_process_log)

    seed = sub.add_parser("seed", help="Import the synthetic tenant data into the database.")
    seed.add_argument("--reset", action="store_true", help="Delete tenant data before importing.")
    seed.set_defaults(func=cmd_seed)

    migrate = sub.add_parser("migrate", help="Apply database migrations.")
    migrate.set_defaults(func=cmd_migrate)

    prune = sub.add_parser("prune", help="Delete expired runs/audit and expire old approvals.")
    prune.add_argument("--trace-days", type=int)
    prune.add_argument("--audit-days", type=int)
    prune.set_defaults(func=cmd_prune)

    token = sub.add_parser("mint-token", help="Print a dev JWT for a user.")
    token.add_argument("--user", required=True)
    token.add_argument("--ttl", type=int, default=15, help="Lifetime in minutes")
    token.set_defaults(func=cmd_mint_token)

    users = sub.add_parser("users", help="Admin: list/create/update users.")
    users_sub = users.add_subparsers(dest="users_command", required=True)
    users_list = users_sub.add_parser("list")
    users_list.set_defaults(func=cmd_users)
    users_create = users_sub.add_parser("create")
    users_create.add_argument("--id", required=True)
    users_create.add_argument("--name", required=True)
    users_create.add_argument("--email", default="")
    users_create.add_argument("--external-id")
    users_create.add_argument("--roles", default="")
    users_create.add_argument("--groups", default="")
    users_create.add_argument("--inactive", action="store_true")
    users_create.set_defaults(func=cmd_users)
    users_update = users_sub.add_parser("update")
    users_update.add_argument("--id", required=True)
    users_update.add_argument("--name")
    users_update.add_argument("--email")
    users_update.add_argument("--external-id")
    users_update.add_argument("--roles")
    users_update.add_argument("--groups")
    users_update.add_argument("--activate", action="store_true")
    users_update.add_argument("--deactivate", action="store_true")
    users_update.set_defaults(func=cmd_users)

    groups = sub.add_parser("groups", help="Admin: list/create groups and manage members.")
    groups_sub = groups.add_subparsers(dest="groups_command", required=True)
    groups_list = groups_sub.add_parser("list")
    groups_list.set_defaults(func=cmd_groups)
    groups_create = groups_sub.add_parser("create")
    groups_create.add_argument("--id", required=True)
    groups_create.add_argument("--name")
    groups_create.add_argument("--description", default="")
    groups_create.set_defaults(func=cmd_groups)
    for name in ("add-member", "remove-member"):
        member = groups_sub.add_parser(name)
        member.add_argument("--group", required=True)
        member.add_argument("--user", required=True)
        member.set_defaults(func=cmd_groups)

    acl = sub.add_parser("acl", help="Admin: inspect and change document ACLs.")
    acl_sub = acl.add_subparsers(dest="acl_command", required=True)
    acl_list = acl_sub.add_parser("list")
    acl_list.add_argument("--document", required=True)
    acl_list.set_defaults(func=cmd_acl)
    for name in ("grant", "revoke"):
        entry = acl_sub.add_parser(name)
        entry.add_argument("--document", required=True)
        entry.add_argument("--principal", required=True, help="user:<id> or group:<id>")
        entry.set_defaults(func=cmd_acl)

    approvals = sub.add_parser("approvals", help="List, approve or reject pending CRM changes.")
    approvals_sub = approvals.add_subparsers(dest="approvals_command", required=True)
    approvals_list = approvals_sub.add_parser("list")
    approvals_list.add_argument("--user", required=True)
    approvals_list.add_argument("--status")
    approvals_list.set_defaults(func=cmd_approvals)
    approvals_approve = approvals_sub.add_parser("approve")
    approvals_approve.add_argument("--id", required=True)
    approvals_approve.add_argument("--user", required=True)
    approvals_approve.set_defaults(func=cmd_approvals)
    approvals_reject = approvals_sub.add_parser("reject")
    approvals_reject.add_argument("--id", required=True)
    approvals_reject.add_argument("--user", required=True)
    approvals_reject.add_argument("--reason", default="")
    approvals_reject.set_defaults(func=cmd_approvals)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except DatabaseError as exc:
        print(f"database error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except LLMNotConfigured as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_USAGE
    except AuditError as exc:
        print(f"audit error: {exc}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())

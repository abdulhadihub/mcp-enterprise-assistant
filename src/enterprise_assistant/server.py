"""FastAPI host for the MCP servers."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from functools import partial
from typing import Annotated, Any, Literal

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from jsonschema import validators as jsonschema_validators
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from .approvals import (
    ApprovalConflict,
    ApprovalForbidden,
    ApprovalNotFound,
    ApprovalService,
)
from .auth import AuthError
from .config import Settings, load_settings
from .crm import Forbidden, InvalidStage, NotFound
from .http_utils import install_common_middleware
from .logging_config import configure_logging
from .models import User
from .ops import register_ops_routes
from .services import Services, build_services
from .sharepoint import UnknownPrincipal
from .tracing import AuditError

logger = logging.getLogger(__name__)

CRM_SERVER_NAME = "crm"
SHAREPOINT_SERVER_NAME = "sharepoint"
PROTECTED_PREFIXES = ("/crm", "/sharepoint")
Stage = Literal[
    "prospect", "outreach", "proposal", "submitted", "awarded", "declined"
]


class ToolValidationError(Exception):
    """Input that passed transport decoding but is invalid for the tool."""


def _header(ctx: Context, name: str) -> str | None:
    headers: Mapping[str, str] | None = ctx.headers
    if headers is None:
        return None
    for key, value in headers.items():
        if key.lower() == name.lower():
            return value
    return None


def _trace_id(ctx: Context) -> str:
    raw = _header(ctx, "x-trace-id") or ""
    if raw and len(raw) <= 64 and all(ch.isalnum() or ch in "-_." for ch in raw):
        return raw
    return "-"


def _require_user(services: Services, ctx: Context) -> User:
    authorization = _header(ctx, "authorization")
    if not authorization or not authorization.lower().startswith("bearer "):
        raise AuthError("missing bearer token")
    return services.auth.authenticate(authorization.split(" ", 1)[1].strip())


def _audit(
    services: Services,
    ctx: Context,
    *,
    user_id: str | None,
    tool: str,
    args: dict[str, Any],
    decision: str,
    reason: str,
    started: float,
) -> None:
    services.audit.record(
        action="tool_call",
        tool=tool,
        resource_type="tool",
        resource_id=tool,
        user_id=user_id,
        decision=decision,
        reason=reason,
        trace_id=_trace_id(ctx),
        args=args,
        latency_ms=round((time.perf_counter() - started) * 1000, 2),
    )


def _safe_audit(services: Services, ctx: Context, **kwargs: Any) -> None:
    try:
        _audit(services, ctx, **kwargs)
    except AuditError:
        logger.exception("audit write failed during a denial/error path")


def _run_tool(
    *,
    services: Services,
    ctx: Context,
    name: str,
    args: dict[str, Any],
    fn: Callable[[User], Any],
) -> Any:
    """Authenticate, rate-limit, execute and audit one tool call."""

    started = time.perf_counter()
    try:
        user = _require_user(services, ctx)
    except AuthError:
        _safe_audit(
            services, ctx, user_id=None, tool=name, args=args,
            decision="denied", reason="unauthenticated", started=started,
        )
        raise ToolError("unauthorized") from None

    settings = services.settings
    if not services.limiter.allow(
        f"tool:{user.id}", limit=settings.tool_rate_limit_per_minute
    ):
        _safe_audit(
            services, ctx, user_id=user.id, tool=name, args=args,
            decision="denied", reason="rate_limited", started=started,
        )
        raise ToolError("rate_limited")

    try:
        result = fn(user)
    except NotFound as exc:
        _safe_audit(
            services, ctx, user_id=user.id, tool=name, args=args,
            decision="denied", reason=exc.reason, started=started,
        )
        raise ToolError("not_found") from None
    except Forbidden as exc:
        _safe_audit(
            services, ctx, user_id=user.id, tool=name, args=args,
            decision="denied", reason=exc.reason, started=started,
        )
        raise ToolError("forbidden") from None
    except ApprovalForbidden as exc:
        _safe_audit(
            services, ctx, user_id=user.id, tool=name, args=args,
            decision="denied", reason=str(exc), started=started,
        )
        raise ToolError("forbidden") from None
    except ApprovalNotFound:
        _safe_audit(
            services, ctx, user_id=user.id, tool=name, args=args,
            decision="denied", reason="not_found", started=started,
        )
        raise ToolError("not_found") from None
    except ApprovalConflict as exc:
        _safe_audit(
            services, ctx, user_id=user.id, tool=name, args=args,
            decision="denied", reason=exc.reason, started=started,
        )
        raise ToolError(f"conflict: {exc.reason}") from None
    except (InvalidStage, ToolValidationError, ValueError) as exc:
        _safe_audit(
            services, ctx, user_id=user.id, tool=name, args=args,
            decision="denied", reason="invalid_input", started=started,
        )
        raise ToolError(f"invalid_input: {exc}") from None
    except UnknownPrincipal as exc:
        _safe_audit(
            services, ctx, user_id=user.id, tool=name, args=args,
            decision="denied", reason="unknown_principal", started=started,
        )
        raise ToolError(f"invalid_input: {exc}") from None
    except AuditError:
        logger.exception("audit write failed inside a tool", extra={"tool": name})
        raise ToolError("audit_unavailable") from None
    except Exception as exc:
        logger.exception("unexpected tool failure", extra={"tool": name})
        _safe_audit(
            services, ctx, user_id=user.id, tool=name, args=args,
            decision="error", reason=type(exc).__name__, started=started,
        )
        raise ToolError("internal_error") from None

    try:
        _audit(
            services, ctx, user_id=user.id, tool=name, args=args,
            decision="allowed", reason="ok", started=started,
        )
    except AuditError:
        logger.exception("audit write failed after a successful tool", extra={"tool": name})
        raise ToolError("audit_unavailable") from None
    return result


async def _call_tool(
    *,
    services: Services,
    ctx: Context,
    name: str,
    args: dict[str, Any],
    fn: Callable[[User], Any],
) -> Any:
    return await run_in_threadpool(
        partial(_run_tool, services=services, ctx=ctx, name=name, args=args, fn=fn)
    )


READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
PROPOSE_CHANGE = ToolAnnotations(
    readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False
)




def _protocol_audit_middleware(services: Services, server_name: str, server: MCPServer):
    """Audit tool calls rejected before the tool body runs."""

    def _param(params: Any, key: str) -> Any:
        if isinstance(params, Mapping):
            return params.get(key)
        return getattr(params, key, None)

    async def middleware(ctx: Any, call_next: Callable[[Any], Any]) -> Any:
        if ctx.method != "tools/call":
            return await call_next(ctx)
        params = ctx.params
        name = _param(params, "name")
        arguments = _param(params, "arguments")
        if not isinstance(arguments, dict):
            arguments = {}
        reason: str | None = None
        if not isinstance(name, str) or not name:
            reason = "invalid_params"
        else:
            tool = server._tool_manager.get_tool(name)  # type: ignore[attr-defined]
            if tool is None:
                reason = "unknown_tool"
            else:
                try:
                    validator_cls = jsonschema_validators.validator_for(
                        tool.parameters,
                        default=jsonschema_validators.Draft202012Validator,
                    )
                    validator = validator_cls(tool.parameters)
                    errors = list(validator.iter_errors(arguments))
                except Exception:
                    errors = []
                if errors:
                    reason = "invalid_arguments"

        if reason is not None:
            trace_id = "-"
            user_id: str | None = None
            request = getattr(ctx, "request", None)
            headers = getattr(request, "headers", None)
            if headers is not None:
                raw_trace = headers.get("x-trace-id", "")
                if raw_trace and len(raw_trace) <= 64 and all(
                    ch.isalnum() or ch in "-_." for ch in raw_trace
                ):
                    trace_id = raw_trace
                authorization = headers.get("authorization", "")
                if authorization.lower().startswith("bearer "):
                    try:
                        user = await run_in_threadpool(
                            services.auth.authenticate,
                            authorization.split(" ", 1)[1].strip(),
                        )
                        user_id = user.id
                    except AuthError:
                        user_id = None
            tool_name = f"{server_name}.{name if isinstance(name, str) and name else '?'}"
            try:
                await run_in_threadpool(
                    lambda: services.audit.record(
                        action="tool_call",
                        tool=tool_name,
                        resource_type="tool",
                        resource_id=tool_name,
                        user_id=user_id,
                        decision="denied",
                        reason=reason,
                        trace_id=trace_id,
                        args={"arguments": arguments},
                    )
                )
            except Exception:
                logger.exception(
                    "failed to audit protocol-level tool error",
                    extra={"tool": tool_name, "reason": reason},
                )
        return await call_next(ctx)

    return middleware


def build_crm_server(services: Services) -> MCPServer:
    server = MCPServer(
        name=CRM_SERVER_NAME,
        instructions=(
            "Tools for the university research CRM. Visibility and edit rights are "
            "enforced for the authenticated user. Funding stage changes are "
            "proposals that the user must confirm."
        ),
    )
    settings = services.settings

    @server.tool(
        name="search_contacts",
        description=(
            "Find research CRM contacts you may see. Matches name, email or "
            "organisation name. Returns contacts and total count."
        ),
        annotations=READ_ONLY,
    )
    async def search_contacts(
        query: Annotated[str, Field(min_length=1, max_length=200)],
        limit: Annotated[int, Field(ge=1, le=50)] = 5,
        offset: Annotated[int, Field(ge=0, le=100000)] = 0,
        *,
        ctx: Context,
    ) -> dict:
        def run(user: User) -> dict:
            items, total = services.crm.search_contacts(user, query, limit, offset)
            return {"contacts": items, "total": total, "limit": limit, "offset": offset}

        return await _call_tool(
            services=services, ctx=ctx, name="crm.search_contacts",
            args={"query": query, "limit": limit, "offset": offset}, fn=run,
        )

    @server.tool(
        name="get_contact",
        description="Fetch one contact by id, if the current user may see it.",
        annotations=READ_ONLY,
    )
    async def get_contact(
        contact_id: Annotated[str, Field(min_length=1, max_length=64)],
        *,
        ctx: Context,
    ) -> dict:
        return await _call_tool(
            services=services, ctx=ctx, name="crm.get_contact",
            args={"contact_id": contact_id},
            fn=lambda user: services.crm.get_contact(user, contact_id),
        )

    @server.tool(
        name="list_funding_opportunities",
        description=(
            "List visible funding opportunities. Filter by organisation id, stage, "
            "owner id and active_only. Paginated with total count."
        ),
        annotations=READ_ONLY,
    )
    async def list_funding_opportunities(
        organisation_id: Annotated[str | None, Field(max_length=64)] = None,
        stage: Stage | None = None,
        owner_id: Annotated[str | None, Field(max_length=64)] = None,
        active_only: bool = False,
        limit: Annotated[int, Field(ge=1, le=100)] = 20,
        offset: Annotated[int, Field(ge=0, le=100000)] = 0,
        *,
        ctx: Context,
    ) -> dict:
        def run(user: User) -> dict:
            items, total = services.crm.list_funding_opportunities(
                user,
                organisation_id=organisation_id,
                stage=stage,
                owner_id=owner_id,
                active_only=active_only,
                limit=limit,
                offset=offset,
            )
            return {
                "funding_opportunities": items,
                "total": total,
                "limit": limit,
                "offset": offset,
            }

        return await _call_tool(
            services=services, ctx=ctx, name="crm.list_funding_opportunities",
            args={
                "organisation_id": organisation_id,
                "stage": stage,
                "owner_id": owner_id,
                "active_only": active_only,
                "limit": limit,
                "offset": offset,
            },
            fn=run,
        )

    @server.tool(
        name="propose_funding_stage_change",
        description=(
            "Propose a funding stage change. This does not change the funding "
            "opportunity. It creates a pending approval that the user must confirm. "
            "Use only when the user explicitly asks. Only the owner or a research "
            "manager may propose."
        ),
        annotations=PROPOSE_CHANGE,
    )
    async def propose_funding_stage_change(
        funding_opportunity_id: Annotated[str, Field(min_length=1, max_length=64)],
        proposed_stage: Stage,
        reason: Annotated[str, Field(max_length=500)] = "",
        *,
        ctx: Context,
    ) -> dict:
        def run(user: User) -> dict:
            return ApprovalService(
                services.database, services.audit, settings
            ).propose(
                user,
                funding_opportunity_id=funding_opportunity_id,
                proposed_stage=proposed_stage,
                reason=reason,
                trace_id=_trace_id(ctx),
            )

        return await _call_tool(
            services=services, ctx=ctx,
            name="crm.propose_funding_stage_change",
            args={
                "funding_opportunity_id": funding_opportunity_id,
                "proposed_stage": proposed_stage,
                "reason": reason,
            },
            fn=run,
        )

    server.middleware.append(_protocol_audit_middleware(services, CRM_SERVER_NAME, server))
    return server


def build_sharepoint_server(services: Services) -> MCPServer:
    server = MCPServer(
        name=SHAREPOINT_SERVER_NAME,
        instructions=(
            "Search and read documents from the internal SharePoint library. "
            "Item-level access controls are enforced by the server for the "
            "authenticated user."
        ),
    )

    @server.tool(
        name="search_documents",
        description=(
            "Search documents the current user is allowed to see. Returns "
            "document id, title, a short snippet and the total match count."
        ),
        annotations=READ_ONLY,
    )
    async def search_documents(
        query: Annotated[str, Field(min_length=1, max_length=200)],
        limit: Annotated[int, Field(ge=1, le=50)] = 5,
        offset: Annotated[int, Field(ge=0, le=100000)] = 0,
        *,
        ctx: Context,
    ) -> dict:
        def run(user: User) -> dict:
            items, total = services.sharepoint.search_documents(
                user, query, limit, offset
            )
            return {"documents": items, "total": total, "limit": limit, "offset": offset}

        return await _call_tool(
            services=services, ctx=ctx, name="sharepoint.search_documents",
            args={"query": query, "limit": limit, "offset": offset}, fn=run,
        )

    @server.tool(
        name="get_document",
        description=(
            "Read one document by id, if the current user may access it. The "
            "content is truncated when longer than max_chars; the response says "
            "whether it was truncated."
        ),
        annotations=READ_ONLY,
    )
    async def get_document(
        document_id: Annotated[str, Field(min_length=1, max_length=64)],
        max_chars: Annotated[int, Field(ge=200, le=20000)] = 8000,
        *,
        ctx: Context,
    ) -> dict:
        return await _call_tool(
            services=services, ctx=ctx, name="sharepoint.get_document",
            args={"document_id": document_id, "max_chars": max_chars},
            fn=lambda user: services.sharepoint.get_document(
                user, document_id, max_chars=max_chars
            ),
        )

    server.middleware.append(
        _protocol_audit_middleware(services, SHAREPOINT_SERVER_NAME, server)
    )
    return server


def _require_bearer(request: Request) -> str | None:
    authorization = request.headers.get("authorization", "")
    if not authorization.lower().startswith("bearer "):
        return None
    token = authorization.split(" ", 1)[1].strip()
    return token or None


def create_app(
    settings: Settings,
    *,
    services: Services | None = None,
    provider_factory: Callable[[], Any] | None = None,
    include_api: bool = True,
) -> FastAPI:
    services = services or build_services(settings)
    crm_server = build_crm_server(services)
    sharepoint_server = build_sharepoint_server(services)

    crm_app = crm_server.streamable_http_app(stateless_http=True, json_response=True)
    sharepoint_app = sharepoint_server.streamable_http_app(
        stateless_http=True, json_response=True
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(crm_app.router.lifespan_context(crm_app))
            await stack.enter_async_context(
                sharepoint_app.router.lifespan_context(sharepoint_app)
            )
            yield
        services.database.dispose()

    app = FastAPI(
        title="Research MCP assistant",
        version="1.0.0",
        lifespan=lifespan,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        redoc_url=None,
    )
    app.state.services = services
    from .api import install_error_handlers, register_api_routes

    install_error_handlers(app)

    @app.middleware("http")
    async def require_mcp_token(request: Request, call_next):
        if request.url.path.startswith(PROTECTED_PREFIXES):
            token = _require_bearer(request)
            if token is None:
                return JSONResponse(
                    {"error": "unauthorized"},
                    status_code=401,
                    headers={"WWW-Authenticate": "Bearer"},
                )
            try:
                user = await run_in_threadpool(services.auth.authenticate, token)
            except AuthError:
                return JSONResponse(
                    {"error": "unauthorized"},
                    status_code=401,
                    headers={"WWW-Authenticate": "Bearer"},
                )
            request.state.user = user
            raw_trace = request.headers.get("x-trace-id", "")
            if raw_trace and len(raw_trace) <= 64 and all(
                ch.isalnum() or ch in "-_." for ch in raw_trace
            ):
                request.state.trace_id = raw_trace
        return await call_next(request)

    # Outermost middleware. Auth failures still get headers and a request id.
    install_common_middleware(app, settings)

    app.mount("/crm", crm_app)
    app.mount("/sharepoint", sharepoint_app)

    register_ops_routes(app, services)

    if include_api:
        register_api_routes(app, services, provider_factory=provider_factory)

    return app


def main() -> None:
    import uvicorn

    settings = load_settings()
    configure_logging(settings.log_level, settings.log_json)
    app = create_app(settings)
    uvicorn.run(app, host=settings.host, port=settings.port, log_level="warning")


if __name__ == "__main__":
    main()

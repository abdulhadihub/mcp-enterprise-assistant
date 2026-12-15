"""FastAPI host with two self-hosted MCP servers (CRM and SharePoint).

Both servers are mounted behind one FastAPI process so the demo runs with a
single command, but each is its own MCP server with its own tool namespace.
Authentication happens at two layers:

1. HTTP middleware rejects any request to /crm or /sharepoint without a valid
   bearer token.
2. Every tool re-verifies the token and applies a record-level permission
   check. The model can choose a tool, but it cannot choose an identity or
   widen the caller's access.
"""

from __future__ import annotations

import time
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any, Callable, Mapping

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from .auth import AuthError, load_users, verify_token
from .config import Settings, load_settings
from .crm import CrmStore, Forbidden, InvalidStage, NotFound
from .models import User
from .sharepoint import SharePointStore
from .tracing import AuditLog

CRM_SERVER_NAME = "crm"
SHAREPOINT_SERVER_NAME = "sharepoint"
PROTECTED_PREFIXES = ("/crm", "/sharepoint")


def _header(ctx: Context, name: str) -> str | None:
    headers: Mapping[str, str] | None = ctx.headers
    if headers is None:
        return None
    for key, value in headers.items():
        if key.lower() == name.lower():
            return value
    return None


def _require_user(ctx: Context, settings: Settings) -> User:
    authorization = _header(ctx, "authorization")
    if not authorization or not authorization.lower().startswith("bearer "):
        raise ToolError("unauthorized")
    try:
        return verify_token(authorization.split(" ", 1)[1], settings)
    except AuthError as exc:
        raise ToolError("unauthorized") from exc


def _record(
    audit: AuditLog,
    ctx: Context,
    *,
    user_id: str | None,
    tool: str,
    args: dict[str, Any],
    decision: str,
    reason: str,
    started: float,
) -> None:
    audit.write(
        user_id=user_id,
        tool=tool,
        args=args,
        decision=decision,
        reason=reason,
        trace_id=_header(ctx, "x-trace-id") or "-",
        latency_ms=round((time.perf_counter() - started) * 1000, 2),
    )


def _run_tool(
    *,
    audit: AuditLog,
    settings: Settings,
    ctx: Context,
    name: str,
    args: dict[str, Any],
    fn: Callable[[User], Any],
) -> Any:
    """Authenticate, run a tool body, and audit the outcome (including denials)."""

    started = time.perf_counter()
    try:
        user = _require_user(ctx, settings)
    except ToolError:
        _record(
            audit, ctx, user_id=None, tool=name, args=args,
            decision="denied", reason="unauthenticated", started=started,
        )
        raise

    try:
        result = fn(user)
    except NotFound as exc:
        # "not_found" and "not_visible" look identical to the model on purpose.
        _record(
            audit, ctx, user_id=user.id, tool=name, args=args,
            decision="denied", reason=exc.reason, started=started,
        )
        raise ToolError("not_found") from exc
    except Forbidden as exc:
        _record(
            audit, ctx, user_id=user.id, tool=name, args=args,
            decision="denied", reason=exc.reason, started=started,
        )
        raise ToolError("forbidden") from exc
    except InvalidStage:
        _record(
            audit, ctx, user_id=user.id, tool=name, args=args,
            decision="denied", reason="invalid_stage", started=started,
        )
        raise ToolError("invalid_stage")
    except Exception as exc:  # unexpected integration failure
        _record(
            audit, ctx, user_id=user.id, tool=name, args=args,
            decision="error", reason=type(exc).__name__, started=started,
        )
        raise

    _record(
        audit, ctx, user_id=user.id, tool=name, args=args,
        decision="allowed", reason="ok", started=started,
    )
    return result


def build_crm_server(store: CrmStore, settings: Settings, audit: AuditLog) -> MCPServer:
    server = MCPServer(
        name=CRM_SERVER_NAME,
        instructions=(
            "Tools for the internal CRM. Visibility and edit rights are enforced by "
            "the server for the authenticated user; tool results only contain data "
            "that user may see."
        ),
    )

    @server.tool(
        name="search_contacts",
        description=(
            "Find CRM contacts the current user is allowed to see. Matches name, "
            "email or account name. Returns contact id, account id and account name."
        ),
    )
    async def search_contacts(query: str, limit: int = 5, *, ctx: Context) -> dict:
        return _run_tool(
            audit=audit, settings=settings, ctx=ctx, name="crm.search_contacts",
            args={"query": query, "limit": limit},
            fn=lambda user: {"contacts": store.search_contacts(user, query, limit)},
        )

    @server.tool(
        name="get_contact",
        description="Fetch one CRM contact by id, if the current user may see it.",
    )
    async def get_contact(contact_id: str, *, ctx: Context) -> dict:
        return _run_tool(
            audit=audit, settings=settings, ctx=ctx, name="crm.get_contact",
            args={"contact_id": contact_id},
            fn=lambda user: store.get_contact(user, contact_id),
        )

    @server.tool(
        name="list_opportunities",
        description=(
            "List visible sales opportunities, optionally filtered by account id "
            "and/or stage. Valid stages: discovery, qualification, proposal, "
            "negotiation, won, lost."
        ),
    )
    async def list_opportunities(
        account_id: str | None = None,
        stage: str | None = None,
        *,
        ctx: Context,
    ) -> dict:
        return _run_tool(
            audit=audit, settings=settings, ctx=ctx, name="crm.list_opportunities",
            args={"account_id": account_id, "stage": stage},
            fn=lambda user: {
                "opportunities": store.list_opportunities(user, account_id, stage)
            },
        )

    @server.tool(
        name="update_opportunity_stage",
        description=(
            "Change the stage of an opportunity the current user may see. Only the "
            "opportunity owner or a sales manager may update it. Call this only when "
            "the user explicitly asks to change the stage."
        ),
    )
    async def update_opportunity_stage(
        opportunity_id: str, stage: str, *, ctx: Context
    ) -> dict:
        return _run_tool(
            audit=audit, settings=settings, ctx=ctx, name="crm.update_opportunity_stage",
            args={"opportunity_id": opportunity_id, "stage": stage},
            fn=lambda user: store.update_opportunity_stage(user, opportunity_id, stage),
        )

    return server


def build_sharepoint_server(
    store: SharePointStore, settings: Settings, audit: AuditLog
) -> MCPServer:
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
            "Search documents the current user is allowed to see. Returns document "
            "id, title and a short snippet."
        ),
    )
    async def search_documents(query: str, limit: int = 5, *, ctx: Context) -> dict:
        return _run_tool(
            audit=audit, settings=settings, ctx=ctx, name="sharepoint.search_documents",
            args={"query": query, "limit": limit},
            fn=lambda user: {"documents": store.search_documents(user, query, limit)},
        )

    @server.tool(
        name="get_document",
        description="Read one document by id, if the current user may access it.",
    )
    async def get_document(document_id: str, *, ctx: Context) -> dict:
        return _run_tool(
            audit=audit, settings=settings, ctx=ctx, name="sharepoint.get_document",
            args={"document_id": document_id},
            fn=lambda user: store.get_document(user, document_id),
        )

    return server


def create_app(settings: Settings) -> FastAPI:
    load_users(settings.users_path)  # validates that the directory file parses
    crm_store = CrmStore.from_file(settings.crm_seed_path)
    sharepoint_store = SharePointStore.from_file(settings.sharepoint_seed_path)
    audit = AuditLog(settings.audit_path)

    crm_server = build_crm_server(crm_store, settings, audit)
    sharepoint_server = build_sharepoint_server(sharepoint_store, settings, audit)

    # Stateless HTTP + JSON responses: every request is authenticated on its own
    # and no per-user state lives in the transport session.
    crm_app = crm_server.streamable_http_app(stateless_http=True, json_response=True)
    sharepoint_app = sharepoint_server.streamable_http_app(
        stateless_http=True, json_response=True
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Lifespans of mounted apps are not run automatically; start both MCP
        # session managers explicitly for the lifetime of the FastAPI process.
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(crm_app.router.lifespan_context(crm_app))
            await stack.enter_async_context(
                sharepoint_app.router.lifespan_context(sharepoint_app)
            )
            yield

    app = FastAPI(
        title="Enterprise MCP assistant - sanitized reference implementation",
        version="0.1.0",
        lifespan=lifespan,
    )

    @app.middleware("http")
    async def require_bearer_token(request, call_next):
        if request.url.path.startswith(PROTECTED_PREFIXES):
            authorization = request.headers.get("authorization", "")
            if not authorization.lower().startswith("bearer "):
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            try:
                verify_token(authorization.split(" ", 1)[1], settings)
            except AuthError:
                return JSONResponse({"error": "unauthorized"}, status_code=401)
        return await call_next(request)

    app.mount("/crm", crm_app)
    app.mount("/sharepoint", sharepoint_app)

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {"status": "ok", "servers": [CRM_SERVER_NAME, SHAREPOINT_SERVER_NAME]}

    return app


def main() -> None:
    import uvicorn

    settings = load_settings()
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port)


if __name__ == "__main__":
    main()

"""HTTP API for chat, runs, approvals and admin."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from starlette.concurrency import run_in_threadpool

from .approvals import (
    ApprovalConflict,
    ApprovalForbidden,
    ApprovalNotFound,
    ApprovalStateError,
)
from .auth import AuthError
from .budget import BudgetGuard
from .config import Settings, load_settings
from .crm import NotFound
from .db import Database
from .directory import (
    Directory,
    DirectoryError,
    DuplicateExternalId,
    DuplicateUser,
    GroupNotFound,
    UserNotFound,
)
from .http_utils import install_common_middleware
from .llm import LLMNotConfigured
from .logging_config import configure_logging
from .models import Message, User
from .ops import register_ops_routes
from .providers import build_provider
from .schema import (
    AuditRecord,
    ChatMessage,
    Conversation,
    Run,
    Span,
)
from .schema import User as UserRow
from .services import Services, build_services
from .sharepoint import UnknownPrincipal
from .tracing import AuditLog, iso_z, utc_now

logger = logging.getLogger(__name__)




class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=100_000)
    conversation_id: str | None = Field(default=None, max_length=36)


class RejectRequest(BaseModel):
    reason: str = Field(default="", max_length=500)


class CreateUserRequest(BaseModel):
    id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    external_id: str | None = Field(default=None, max_length=255)
    name: str = Field(min_length=1, max_length=255)
    email: str = Field(default="", max_length=320)
    roles: list[str] = Field(default_factory=list)
    groups: list[str] = Field(default_factory=list)
    active: bool = True


class UpdateUserRequest(BaseModel):
    external_id: str | None = Field(default=None, max_length=255)
    name: str | None = Field(default=None, min_length=1, max_length=255)
    email: str | None = Field(default=None, max_length=320)
    roles: list[str] | None = None
    groups: list[str] | None = None
    active: bool | None = None


class CreateGroupRequest(BaseModel):
    id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    name: str | None = Field(default=None, max_length=255)
    description: str = Field(default="", max_length=1000)


class MembershipRequest(BaseModel):
    user_id: str = Field(min_length=1, max_length=64)


class AclRequest(BaseModel):
    principal: str = Field(pattern=r"^(user|group):[A-Za-z0-9_.-]+$")


class UserView(BaseModel):
    id: str
    external_id: str
    name: str
    email: str
    roles: list[str]
    groups: list[str]
    active: bool


class ToolCallView(BaseModel):
    name: str
    arguments: dict[str, Any]
    ok: bool
    error: str | None
    latency_ms: float


class RunView(BaseModel):
    trace_id: str
    status: str
    answer: str
    steps: int
    model: str
    provider: str
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float
    latency_ms: float
    usage_source: str
    error: str | None
    tool_calls: list[ToolCallView]
    unavailable_servers: list[str]


class ChatResponse(BaseModel):
    conversation_id: str
    run: RunView
    pending_approvals: list[dict[str, Any]]




class ConversationNotFound(Exception):
    pass


def _extract_bearer(request: Request) -> str | None:
    authorization = request.headers.get("authorization", "")
    if not authorization.lower().startswith("bearer "):
        return None
    token = authorization.split(" ", 1)[1].strip()
    return token or None


def _user_view(user: User) -> dict[str, Any]:
    return {
        "id": user.id,
        "external_id": user.external_id or user.id,
        "name": user.name,
        "email": user.email,
        "roles": sorted(user.roles),
        "groups": sorted(user.groups),
        "active": user.active,
    }


def _run_view(result: Any) -> dict[str, Any]:
    return {
        "trace_id": result.trace_id,
        "status": result.status,
        "answer": result.answer,
        "steps": result.steps,
        "model": result.model,
        "provider": result.provider,
        "prompt_tokens": result.prompt_tokens,
        "completion_tokens": result.completion_tokens,
        "cost_usd": result.cost_usd,
        "latency_ms": result.latency_ms,
        "usage_source": result.usage_source,
        "error": result.error,
        "tool_calls": [
            {
                "name": record.name,
                "arguments": record.arguments,
                "ok": record.ok,
                "error": record.error,
                "latency_ms": record.latency_ms,
            }
            for record in result.tool_calls
        ],
        "unavailable_servers": result.unavailable_servers,
    }


def _run_row_dict(run: Run) -> dict[str, Any]:
    return {
        "trace_id": run.id,
        "conversation_id": run.conversation_id,
        "status": run.status,
        "request": run.request,
        "answer": run.answer,
        "error": run.error,
        "steps": run.steps,
        "model": run.model,
        "provider": run.provider,
        "prompt_tokens": run.prompt_tokens,
        "completion_tokens": run.completion_tokens,
        "cost_usd": run.cost_usd,
        "latency_ms": run.latency_ms,
        "created_at": iso_z(run.created_at),
        "ended_at": iso_z(run.ended_at),
    }


def _span_row_dict(span: Span) -> dict[str, Any]:
    return {
        "id": span.id,
        "kind": span.kind,
        "name": span.name,
        "server": span.server,
        "tool": span.tool,
        "step": span.step,
        "status": span.status,
        "started_at": iso_z(span.started_at),
        "latency_ms": span.latency_ms,
        "attributes": span.attributes,
    }


def _prepare_chat(
    database: Database, user: User, message: str, conversation_id: str | None
) -> tuple[str, list[Message]]:
    now = utc_now()
    with database.session() as session:
        if conversation_id:
            conversation = session.get(Conversation, conversation_id)
            if conversation is None or conversation.user_id != user.id:
                raise ConversationNotFound(conversation_id)
        else:
            conversation = Conversation(
                id=str(uuid.uuid4()),
                user_id=user.id,
                title=message.strip()[:80],
                created_at=now,
                updated_at=now,
            )
            session.add(conversation)
            session.flush()

        rows = list(
            session.scalars(
                select(ChatMessage)
                .where(
                    ChatMessage.conversation_id == conversation.id,
                    ChatMessage.role.in_(("user", "assistant")),
                )
                .order_by(ChatMessage.id.desc())
                .limit(200)
            )
        )
        rows.reverse()
        history = [
            Message(role=row.role, content=row.content)  # type: ignore[arg-type]
            for row in rows
            if row.content
        ]
        session.add(
            ChatMessage(
                conversation_id=conversation.id,
                role="user",
                content=message,
                created_at=now,
            )
        )
        conversation.updated_at = now
        if not conversation.title:
            conversation.title = message.strip()[:80]
        session.commit()
        return conversation.id, history


def _append_assistant_message(
    database: Database, conversation_id: str, answer: str, run_id: str
) -> None:
    if not answer:
        return
    now = utc_now()
    with database.session() as session:
        conversation = session.get(Conversation, conversation_id)
        if conversation is None:
            return
        session.add(
            ChatMessage(
                conversation_id=conversation_id,
                role="assistant",
                content=answer,
                run_id=run_id,
                created_at=now,
            )
        )
        conversation.updated_at = now
        session.commit()


def _list_conversations(database: Database, user_id: str, limit: int = 50) -> list[dict[str, Any]]:
    with database.session() as session:
        rows = session.execute(
            select(Conversation, func.count(ChatMessage.id))
            .outerjoin(ChatMessage, ChatMessage.conversation_id == Conversation.id)
            .where(Conversation.user_id == user_id)
            .group_by(Conversation.id)
            .order_by(Conversation.updated_at.desc())
            .limit(limit)
        ).all()
        return [
            {
                "id": conversation.id,
                "title": conversation.title,
                "message_count": int(count or 0),
                "created_at": iso_z(conversation.created_at),
                "updated_at": iso_z(conversation.updated_at),
            }
            for conversation, count in rows
        ]


def _conversation_detail(database: Database, user_id: str, conversation_id: str) -> dict[str, Any] | None:
    with database.session() as session:
        conversation = session.get(Conversation, conversation_id)
        if conversation is None or conversation.user_id != user_id:
            return None
        rows = list(
            session.scalars(
                select(ChatMessage)
                .where(ChatMessage.conversation_id == conversation_id)
                .order_by(ChatMessage.id.desc())
                .limit(200)
            )
        )
        rows.reverse()
        return {
            "id": conversation.id,
            "title": conversation.title,
            "created_at": iso_z(conversation.created_at),
            "updated_at": iso_z(conversation.updated_at),
            "messages": [
                {
                    "id": row.id,
                    "role": row.role,
                    "content": row.content,
                    "run_id": row.run_id,
                    "created_at": iso_z(row.created_at),
                }
                for row in rows
            ],
        }


def _delete_conversation(
    database: Database,
    user_id: str,
    conversation_id: str,
    *,
    audit: AuditLog | None = None,
    trace_id: str = "",
) -> bool:
    with database.session() as session:
        conversation = session.get(Conversation, conversation_id)
        if conversation is None or conversation.user_id != user_id:
            return False
        session.delete(conversation)
        if audit is not None:
            audit.add(
                session,
                action="conversation_deleted",
                decision="allowed",
                reason="user_request",
                trace_id=trace_id,
                user_id=user_id,
                resource_type="conversation",
                resource_id=conversation_id,
            )
        session.commit()
        return True


def _list_runs(
    database: Database, user_id: str, conversation_id: str | None, limit: int
) -> list[dict[str, Any]]:
    with database.session() as session:
        statement = select(Run).where(Run.user_id == user_id)
        if conversation_id:
            statement = statement.where(Run.conversation_id == conversation_id)
        rows = list(
            session.scalars(statement.order_by(Run.created_at.desc()).limit(limit))
        )
        return [_run_row_dict(run) for run in rows]


def _run_detail(database: Database, user_id: str, trace_id: str) -> dict[str, Any] | None:
    with database.session() as session:
        run = session.get(Run, trace_id)
        if run is None or run.user_id != user_id:
            return None
        spans = list(
            session.scalars(
                select(Span).where(Span.run_id == trace_id).order_by(Span.started_at, Span.id)
            )
        )
        return {"run": _run_row_dict(run), "spans": [_span_row_dict(span) for span in spans]}


def _list_audit(
    database: Database,
    *,
    trace_id: str | None,
    user_id: str | None,
    decision: str | None,
    action: str | None,
    limit: int,
) -> list[dict[str, Any]]:
    with database.session() as session:
        statement = select(AuditRecord)
        if trace_id:
            statement = statement.where(AuditRecord.trace_id == trace_id)
        if user_id:
            statement = statement.where(AuditRecord.user_id == user_id)
        if decision:
            statement = statement.where(AuditRecord.decision == decision)
        if action:
            statement = statement.where(AuditRecord.action == action)
        rows = list(
            session.scalars(statement.order_by(AuditRecord.ts.desc()).limit(limit))
        )
        return [
            {
                "id": row.id,
                "ts": iso_z(row.ts),
                "trace_id": row.trace_id,
                "user_id": row.user_id,
                "action": row.action,
                "tool": row.tool,
                "resource_type": row.resource_type,
                "resource_id": row.resource_id,
                "decision": row.decision,
                "reason": row.reason,
                "args": row.args,
                "latency_ms": row.latency_ms,
            }
            for row in rows
        ]


def _count_active_admins(database: Database) -> int:
    with database.session() as session:
        users = list(session.scalars(select(UserRow)))
        return sum(
            1
            for user in users
            if user.active and "admin" in (user.roles or [])
        )




def register_api_routes(
    app: FastAPI,
    services: Services,
    *,
    provider_factory: Callable[[], Any] | None = None,
) -> None:
    settings = services.settings
    directory = Directory(services.database)
    router = APIRouter(prefix="/api/v1", tags=["assistant"])
    provider_cache: dict[str, Any] = {}
    cache_provider = provider_factory is None
    budget_guard = BudgetGuard(services.database, settings)

    def get_provider() -> Any:
        if cache_provider:
            if "provider" not in provider_cache:
                provider_cache["provider"] = build_provider(settings)
            return provider_cache["provider"]
        assert provider_factory is not None
        return provider_factory()

    async def current_user(request: Request) -> User:
        token = _extract_bearer(request)
        if token is None:
            raise HTTPException(
                status_code=401,
                detail="unauthorized",
                headers={"WWW-Authenticate": "Bearer"},
            )
        try:
            user = await run_in_threadpool(services.auth.authenticate, token)
        except AuthError:
            raise HTTPException(
                status_code=401,
                detail="unauthorized",
                headers={"WWW-Authenticate": "Bearer"},
            ) from None
        request.state.user = user
        request.state.token = token
        return user

    async def require_admin(user: User = Depends(current_user)) -> User:
        if not user.has_role("admin"):
            raise HTTPException(status_code=403, detail="admin_required")
        return user

    async def audit_api(
        *,
        action: str,
        decision: str,
        reason: str,
        actor: User,
        trace_id: str = "",
        resource_type: str | None = None,
        resource_id: str | None = None,
        args: dict[str, Any] | None = None,
    ) -> None:
        try:
            await run_in_threadpool(
                lambda: services.audit.record(
                    action=action,
                    decision=decision,
                    reason=reason,
                    trace_id=trace_id,
                    user_id=actor.id,
                    resource_type=resource_type,
                    resource_id=resource_id,
                    args=args or {},
                )
            )
        except Exception:
            logger.exception("api audit write failed", extra={"action": action})
            raise HTTPException(
                status_code=503, detail="audit_unavailable"
            ) from None

    async def audit_admin(
        request: Request,
        *,
        action: str,
        actor: User,
        resource_type: str | None = None,
        resource_id: str | None = None,
        args: dict[str, Any] | None = None,
    ) -> None:
        await audit_api(
            action=action,
            decision="allowed",
            reason="admin",
            actor=actor,
            trace_id=getattr(request.state, "request_id", ""),
            resource_type=resource_type,
            resource_id=resource_id,
            args=args,
        )


    @router.get("/me", response_model=UserView)
    async def me(user: User = Depends(current_user)) -> dict[str, Any]:
        return _user_view(user)


    @router.post("/chat", response_model=ChatResponse)
    async def chat(
        payload: ChatRequest,
        request: Request,
        user: User = Depends(current_user),
    ) -> dict[str, Any]:
        message = payload.message.strip()
        if not message:
            raise HTTPException(status_code=400, detail="message_empty")
        if len(message) > settings.max_message_chars:
            raise HTTPException(
                status_code=400,
                detail=f"message_too_long: max {settings.max_message_chars} characters",
            )
        if not services.limiter.allow(
            f"chat:{user.id}", limit=settings.chat_rate_limit_per_minute
        ):
            await audit_api(
                action="chat",
                decision="denied",
                reason="rate_limited",
                actor=user,
                trace_id=getattr(request.state, "request_id", ""),
            )
            raise HTTPException(
                status_code=429,
                detail="rate_limited",
                headers={"Retry-After": "60"},
            )
        try:
            provider = get_provider()
        except LLMNotConfigured as exc:
            raise HTTPException(
                status_code=503, detail=f"llm_not_configured: {exc}"
            ) from None
        except Exception:
            logger.exception("failed to build LLM provider")
            raise HTTPException(status_code=503, detail="llm_unavailable") from None

        decision = await run_in_threadpool(
            budget_guard.reserve, user.id, settings.max_cost_usd_per_run
        )
        if not decision.allowed:
            await audit_api(
                action="chat",
                decision="denied",
                reason="daily_cost_limit_exceeded",
                actor=user,
                trace_id=getattr(request.state, "request_id", ""),
                args={
                    "spent_usd": round(decision.spent_usd, 6),
                    "reserved_usd": round(decision.reserved_usd, 6),
                    "limit_usd": decision.limit_usd,
                },
            )
            raise HTTPException(status_code=429, detail="daily_cost_limit_exceeded")

        run_settings = settings
        if decision.limit_usd > 0 and decision.run_cost_limit_usd > 0:
            run_settings = replace(
                settings, max_cost_usd_per_run=decision.run_cost_limit_usd
            )
        try:
            try:
                conversation_id, history = await run_in_threadpool(
                    _prepare_chat, services.database, user, message, payload.conversation_id
                )
            except ConversationNotFound:
                raise HTTPException(status_code=404, detail="conversation_not_found") from None

            token = request.state.token
            try:
                run = await services_run_agent(
                    services=services,
                    user=user,
                    token=token,
                    request=message,
                    provider=provider,
                    history=history,
                    conversation_id=conversation_id,
                    settings=run_settings,
                )
            except Exception:
                logger.exception("chat run failed before completion")
                raise HTTPException(status_code=500, detail="run_failed") from None
            request.state.trace_id = run.trace_id

            await run_in_threadpool(
                _append_assistant_message,
                services.database,
                conversation_id,
                run.answer,
                run.trace_id,
            )
            pending = await run_in_threadpool(
                services.approvals.pending_for_run, run.trace_id
            )
            await audit_api(
                action="chat",
                decision="allowed" if run.status == "ok" else "error",
                reason=run.status,
                actor=user,
                trace_id=run.trace_id,
                resource_type="run",
                resource_id=run.trace_id,
                args={
                    "conversation_id": conversation_id,
                    "steps": run.steps,
                    "tokens": run.prompt_tokens + run.completion_tokens,
                    "cost_usd": run.cost_usd,
                },
            )
            return {
                "conversation_id": conversation_id,
                "run": _run_view(run),
                "pending_approvals": pending,
            }
        finally:
            await run_in_threadpool(budget_guard.release, decision.reservation_id)


    @router.get("/conversations")
    async def conversations(
        limit: int = Query(default=50, ge=1, le=200),
        user: User = Depends(current_user),
    ) -> list[dict[str, Any]]:
        return await run_in_threadpool(
            _list_conversations, services.database, user.id, limit
        )

    @router.get("/conversations/{conversation_id}")
    async def conversation_detail(
        conversation_id: str, user: User = Depends(current_user)
    ) -> dict[str, Any]:
        detail = await run_in_threadpool(
            _conversation_detail, services.database, user.id, conversation_id
        )
        if detail is None:
            raise HTTPException(status_code=404, detail="conversation_not_found")
        return detail

    @router.delete("/conversations/{conversation_id}")
    async def delete_conversation(
        conversation_id: str,
        request: Request,
        user: User = Depends(current_user),
    ) -> dict[str, Any]:
        deleted = await run_in_threadpool(
            lambda: _delete_conversation(
                services.database,
                user.id,
                conversation_id,
                audit=services.audit,
                trace_id=getattr(request.state, "request_id", ""),
            )
        )
        if not deleted:
            raise HTTPException(status_code=404, detail="conversation_not_found")
        return {"deleted": True}


    @router.get("/runs")
    async def runs(
        conversation_id: str | None = None,
        limit: int = Query(default=20, ge=1, le=100),
        user: User = Depends(current_user),
    ) -> list[dict[str, Any]]:
        return await run_in_threadpool(
            _list_runs, services.database, user.id, conversation_id, limit
        )

    @router.get("/runs/{trace_id}")
    async def run_detail(
        trace_id: str, user: User = Depends(current_user)
    ) -> dict[str, Any]:
        detail = await run_in_threadpool(
            _run_detail, services.database, user.id, trace_id
        )
        if detail is None:
            raise HTTPException(status_code=404, detail="run_not_found")
        return detail


    @router.get("/approvals")
    async def approvals(
        status: str | None = Query(default=None, pattern=r"^(pending|executed|rejected|expired|conflict)$"),
        limit: int = Query(default=50, ge=1, le=100),
        user: User = Depends(current_user),
    ) -> list[dict[str, Any]]:
        return await run_in_threadpool(
            services.approvals.list_for_user, user, status=status, limit=limit
        )

    @router.post("/approvals/{approval_id}/approve")
    async def approve(
        approval_id: str, user: User = Depends(current_user)
    ) -> dict[str, Any]:
        try:
            return await run_in_threadpool(
                services.approvals.approve, user, approval_id
            )
        except ApprovalNotFound:
            raise HTTPException(status_code=404, detail="approval_not_found") from None
        except ApprovalForbidden as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from None
        except ApprovalConflict as exc:
            raise HTTPException(
                status_code=409,
                detail={
                    "error": "approval_conflict",
                    "reason": exc.reason,
                    "current_stage": exc.current_stage,
                },
            ) from None
        except ApprovalStateError as exc:
            raise HTTPException(
                status_code=409,
                detail={"error": "approval_state", "status": exc.status},
            ) from None

    @router.post("/approvals/{approval_id}/reject")
    async def reject(
        approval_id: str,
        payload: RejectRequest,
        user: User = Depends(current_user),
    ) -> dict[str, Any]:
        try:
            return await run_in_threadpool(
                services.approvals.reject, user, approval_id, reason=payload.reason
            )
        except ApprovalNotFound:
            raise HTTPException(status_code=404, detail="approval_not_found") from None
        except ApprovalStateError as exc:
            raise HTTPException(
                status_code=409,
                detail={"error": "approval_state", "status": exc.status},
            ) from None


    @router.get("/admin/users", response_model=list[UserView])
    async def admin_users(
        request: Request, admin: User = Depends(require_admin)
    ) -> list[dict[str, Any]]:
        users = [_user_view(user) for user in await run_in_threadpool(directory.list_users)]
        await audit_admin(request, action="admin_view_users", actor=admin)
        return users

    @router.post("/admin/users", response_model=UserView, status_code=201)
    async def admin_create_user(
        payload: CreateUserRequest,
        request: Request,
        admin: User = Depends(require_admin),
    ) -> dict[str, Any]:
        try:
            user = await run_in_threadpool(
                lambda: directory.create_user(
                    id=payload.id,
                    external_id=payload.external_id,
                    name=payload.name,
                    email=payload.email,
                    roles=payload.roles,
                    groups=payload.groups,
                    active=payload.active,
                    audit=services.audit,
                    actor_id=admin.id,
                    trace_id=getattr(request.state, "request_id", ""),
                )
            )
        except DuplicateUser:
            raise HTTPException(status_code=409, detail="user_already_exists") from None
        except DuplicateExternalId:
            raise HTTPException(status_code=409, detail="external_id_taken") from None
        except GroupNotFound as exc:
            raise HTTPException(status_code=400, detail=f"unknown_group: {exc}") from None
        return _user_view(user)

    @router.patch("/admin/users/{user_id}", response_model=UserView)
    async def admin_update_user(
        user_id: str,
        payload: UpdateUserRequest,
        request: Request,
        admin: User = Depends(require_admin),
    ) -> dict[str, Any]:
        changes = payload.model_dump(exclude_unset=True)
        if user_id == admin.id and (
            "roles" in changes or "groups" in changes or "external_id" in changes
        ):
            raise HTTPException(status_code=409, detail="self_access_change_forbidden")
        try:
            current = await run_in_threadpool(directory.get, user_id)
        except UserNotFound:
            raise HTTPException(status_code=404, detail="user_not_found") from None
        new_roles = changes.get("roles")
        new_active = changes.get("active")
        loses_admin = "admin" in current.roles and (
            (new_roles is not None and "admin" not in new_roles)
            or (new_active is False)
        )
        if loses_admin:
            admins = await run_in_threadpool(_count_active_admins, services.database)
            if admins <= 1:
                raise HTTPException(status_code=409, detail="last_admin")
        try:
            user = await run_in_threadpool(
                lambda: directory.update_user(
                    user_id,
                    **changes,
                    audit=services.audit,
                    actor_id=admin.id,
                    trace_id=getattr(request.state, "request_id", ""),
                )
            )
        except UserNotFound:
            raise HTTPException(status_code=404, detail="user_not_found") from None
        except DuplicateExternalId:
            raise HTTPException(status_code=409, detail="external_id_taken") from None
        except GroupNotFound as exc:
            raise HTTPException(status_code=400, detail=f"unknown_group: {exc}") from None
        return _user_view(user)

    @router.get("/admin/groups")
    async def admin_groups(
        request: Request, admin: User = Depends(require_admin)
    ) -> list[dict[str, Any]]:
        groups = await run_in_threadpool(directory.list_groups)
        await audit_admin(request, action="admin_view_groups", actor=admin)
        return groups

    @router.post("/admin/groups", status_code=201)
    async def admin_create_group(
        payload: CreateGroupRequest,
        request: Request,
        admin: User = Depends(require_admin),
    ) -> dict[str, Any]:
        try:
            group = await run_in_threadpool(
                lambda: directory.create_group(
                    id=payload.id,
                    name=payload.name,
                    description=payload.description,
                    audit=services.audit,
                    actor_id=admin.id,
                    trace_id=getattr(request.state, "request_id", ""),
                )
            )
        except DirectoryError:
            raise HTTPException(status_code=409, detail="group_already_exists") from None
        return group

    @router.post("/admin/groups/{group_id}/members")
    async def admin_add_member(
        group_id: str,
        payload: MembershipRequest,
        request: Request,
        admin: User = Depends(require_admin),
    ) -> dict[str, Any]:
        try:
            added = await run_in_threadpool(
                lambda: directory.add_group_member(
                    group_id,
                    payload.user_id,
                    audit=services.audit,
                    actor_id=admin.id,
                    trace_id=getattr(request.state, "request_id", ""),
                )
            )
        except GroupNotFound:
            raise HTTPException(status_code=404, detail="group_not_found") from None
        except UserNotFound:
            raise HTTPException(status_code=404, detail="user_not_found") from None
        return {"group_id": group_id, "user_id": payload.user_id, "added": added}

    @router.delete("/admin/groups/{group_id}/members/{user_id}")
    async def admin_remove_member(
        group_id: str,
        user_id: str,
        request: Request,
        admin: User = Depends(require_admin),
    ) -> dict[str, Any]:
        try:
            removed = await run_in_threadpool(
                lambda: directory.remove_group_member(
                    group_id,
                    user_id,
                    audit=services.audit,
                    actor_id=admin.id,
                    trace_id=getattr(request.state, "request_id", ""),
                )
            )
        except GroupNotFound:
            raise HTTPException(status_code=404, detail="group_not_found") from None
        except UserNotFound:
            raise HTTPException(status_code=404, detail="user_not_found") from None
        return {"group_id": group_id, "user_id": user_id, "removed": removed}

    @router.get("/admin/documents/{document_id}/acl")
    async def admin_document_acl(
        document_id: str,
        request: Request,
        admin: User = Depends(require_admin),
    ) -> dict[str, Any]:
        try:
            acl = await run_in_threadpool(services.sharepoint.list_acl, document_id)
        except NotFound:
            raise HTTPException(status_code=404, detail="document_not_found") from None
        await audit_admin(
            request,
            action="admin_view_acl",
            actor=admin,
            resource_type="document",
            resource_id=document_id,
        )
        return {"document_id": document_id, "acl": acl}

    @router.post("/admin/documents/{document_id}/acl")
    async def admin_grant_acl(
        document_id: str,
        payload: AclRequest,
        request: Request,
        admin: User = Depends(require_admin),
    ) -> dict[str, Any]:
        try:
            added = await run_in_threadpool(
                lambda: services.sharepoint.grant_access(
                    document_id,
                    payload.principal,
                    audit=services.audit,
                    actor_id=admin.id,
                    trace_id=getattr(request.state, "request_id", ""),
                )
            )
        except NotFound:
            raise HTTPException(status_code=404, detail="document_not_found") from None
        except UnknownPrincipal:
            raise HTTPException(status_code=400, detail="unknown_principal") from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {"document_id": document_id, "principal": payload.principal, "added": added}

    @router.delete("/admin/documents/{document_id}/acl/{principal}")
    async def admin_revoke_acl(
        document_id: str,
        principal: str,
        request: Request,
        admin: User = Depends(require_admin),
    ) -> dict[str, Any]:
        try:
            removed = await run_in_threadpool(
                lambda: services.sharepoint.revoke_access(
                    document_id,
                    principal,
                    audit=services.audit,
                    actor_id=admin.id,
                    trace_id=getattr(request.state, "request_id", ""),
                )
            )
        except NotFound:
            raise HTTPException(status_code=404, detail="document_not_found") from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {"document_id": document_id, "principal": principal, "removed": removed}

    @router.get("/admin/audit")
    async def admin_audit(
        request: Request,
        trace_id: str | None = None,
        user_id: str | None = None,
        decision: str | None = Query(default=None, pattern=r"^(allowed|denied|error)$"),
        action: str | None = None,
        limit: int = Query(default=100, ge=1, le=500),
        admin: User = Depends(require_admin),
    ) -> list[dict[str, Any]]:
        records = await run_in_threadpool(
            lambda: _list_audit(
                services.database,
                trace_id=trace_id,
                user_id=user_id,
                decision=decision,
                action=action,
                limit=limit,
            )
        )
        await audit_admin(
            request,
            action="admin_view_audit",
            actor=admin,
            args={"trace_id": trace_id, "user_id": user_id, "decision": decision, "action": action},
        )
        return records

    app.include_router(router)


async def services_run_agent(
    *,
    services: Services,
    user: User,
    token: str,
    request: str,
    provider: Any,
    history: list[Message] | None,
    conversation_id: str | None,
    settings: Settings | None = None,
) -> Any:
    from .agent import run_agent

    return await run_agent(
        settings=settings or services.settings,
        database=services.database,
        audit=services.audit,
        user=user,
        token=token,
        request=request,
        provider=provider,
        history=history,
        conversation_id=conversation_id,
    )


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(HTTPException)
    async def _http_exception(request: Request, exc: HTTPException):
        return JSONResponse(
            {
                "error": "request_failed",
                "detail": exc.detail,
                "request_id": getattr(request.state, "request_id", None),
            },
            status_code=exc.status_code,
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_exception(request: Request, exc: RequestValidationError):
        return JSONResponse(
            {
                "error": "validation_error",
                "detail": exc.errors(),
                "request_id": getattr(request.state, "request_id", None),
            },
            status_code=422,
        )


def create_api_app(
    settings: Settings,
    *,
    provider_factory: Callable[[], Any] | None = None,
) -> FastAPI:
    services = build_services(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        services.database.dispose()

    app = FastAPI(
        title="Research MCP assistant API",
        version="1.0.0",
        lifespan=lifespan,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        redoc_url=None,
    )
    app.state.services = services
    install_common_middleware(app, settings)
    install_error_handlers(app)
    register_ops_routes(app, services)
    register_api_routes(app, services, provider_factory=provider_factory)
    return app


def main() -> None:
    import uvicorn

    settings = load_settings()
    configure_logging(settings.log_level, settings.log_json)
    app = create_api_app(settings)
    uvicorn.run(app, host=settings.host, port=settings.port, log_level="warning")


if __name__ == "__main__":
    main()

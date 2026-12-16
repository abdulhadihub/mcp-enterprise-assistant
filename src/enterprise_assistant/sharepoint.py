"""Document store and ACL checks."""

from __future__ import annotations

from typing import Any

from sqlalchemy import and_, delete, exists, func, or_, select
from sqlalchemy.orm import Session

from .crm import NotFound
from .db import Database
from .models import User
from .schema import Document, Group, document_acl
from .schema import User as UserRow
from .tracing import AuditLog

_CONTENT_LIMIT = 20_000


class UnknownPrincipal(Exception):
    pass


def _visible_clause(user: User):  # type: ignore[no-untyped-def]
    principals = [
        and_(
            document_acl.c.principal_type == "group",
            document_acl.c.principal_id == group,
        )
        for group in sorted(user.groups)
    ]
    if user.id:
        principals.append(
            and_(
                document_acl.c.principal_type == "user",
                document_acl.c.principal_id == user.id,
            )
        )
    return exists(
        select(1).where(
            document_acl.c.document_id == Document.id,
            or_(*principals),
        )
    )


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _clamp(limit: int, offset: int) -> tuple[int, int]:
    try:
        limit_int = int(limit)
    except (TypeError, ValueError):
        limit_int = 5
    try:
        offset_int = int(offset)
    except (TypeError, ValueError):
        offset_int = 0
    return max(1, min(limit_int, 50)), max(0, min(offset_int, 100_000))


class SharePointStore:
    def __init__(self, database: Database) -> None:
        self._database = database

    @staticmethod
    def _snippet(content: str, length: int = 180) -> str:
        return content if len(content) <= length else content[:length].rstrip() + "..."

    def search_documents(
        self, user: User, query: str, limit: int = 5, offset: int = 0
    ) -> tuple[list[dict[str, Any]], int]:
        limit, offset = _clamp(limit, offset)
        needle = (query or "").strip().lower()
        if not needle:
            return [], 0
        pattern = f"%{_escape_like(needle)}%"
        match = or_(
            func.lower(Document.title).like(pattern, escape="\\"),
            func.lower(Document.content).like(pattern, escape="\\"),
        )
        with self._database.session() as session:
            visible = _visible_clause(user)
            base = select(Document).where(match, visible)
            count_stmt = select(func.count(Document.id)).where(match, visible)
            total = int(session.scalar(count_stmt) or 0)
            rows = session.scalars(
                base.order_by(Document.title, Document.id).offset(offset).limit(limit)
            )
            items = [
                {"id": doc.id, "title": doc.title, "snippet": self._snippet(doc.content)}
                for doc in rows
            ]
            return items, total

    def get_document(
        self, user: User, document_id: str, *, max_chars: int = _CONTENT_LIMIT
    ) -> dict[str, Any]:
        with self._database.session() as session:
            document = session.get(Document, document_id)
            if document is None:
                raise NotFound("not_found")
            visible = session.scalar(
                select(func.count())
                .select_from(Document)
                .where(Document.id == document_id, _visible_clause(user))
            )
            if not visible:
                raise NotFound("not_visible")
            content = document.content
            truncated = len(content) > max_chars
            if truncated:
                content = content[:max_chars]
            return {
                "id": document.id,
                "title": document.title,
                "content": content,
                "truncated": truncated,
            }


    def _require_document(self, session: Session, document_id: str) -> Document:
        document = session.get(Document, document_id)
        if document is None:
            raise NotFound("not_found")
        return document

    def list_acl(self, document_id: str) -> list[str]:
        with self._database.session() as session:
            self._require_document(session, document_id)
            rows = session.execute(
                select(document_acl.c.principal_type, document_acl.c.principal_id).where(
                    document_acl.c.document_id == document_id
                )
            ).all()
            return sorted(f"{kind}:{principal}" for kind, principal in rows)

    def grant_access(
        self,
        document_id: str,
        principal: str,
        *,
        audit: AuditLog | None = None,
        actor_id: str | None = None,
        trace_id: str = "",
    ) -> bool:
        if ":" not in principal:
            raise ValueError("principal must be user:<id> or group:<id>")
        principal_type, principal_id = principal.split(":", 1)
        if principal_type not in {"user", "group"} or not principal_id:
            raise ValueError("principal must be user:<id> or group:<id>")
        with self._database.session() as session:
            self._require_document(session, document_id)
            if principal_type == "user":
                if session.get(UserRow, principal_id) is None:
                    raise UnknownPrincipal(principal)
            else:
                if session.get(Group, principal_id) is None:
                    raise UnknownPrincipal(principal)
            existing = session.execute(
                select(document_acl.c.document_id).where(
                    document_acl.c.document_id == document_id,
                    document_acl.c.principal_type == principal_type,
                    document_acl.c.principal_id == principal_id,
                )
            ).first()
            changed = existing is None
            if changed:
                session.execute(
                    document_acl.insert().values(
                        document_id=document_id,
                        principal_type=principal_type,
                        principal_id=principal_id,
                    )
                )
            if audit is not None:
                audit.add(
                    session,
                    action="acl_grant",
                    decision="allowed",
                    reason="admin",
                    trace_id=trace_id,
                    user_id=actor_id,
                    resource_type="document",
                    resource_id=document_id,
                    args={"principal": principal, "changed": changed},
                )
            session.commit()
            return changed

    def revoke_access(
        self,
        document_id: str,
        principal: str,
        *,
        audit: AuditLog | None = None,
        actor_id: str | None = None,
        trace_id: str = "",
    ) -> bool:
        if ":" not in principal:
            raise ValueError("principal must be user:<id> or group:<id>")
        principal_type, principal_id = principal.split(":", 1)
        if principal_type not in {"user", "group"} or not principal_id:
            raise ValueError("principal must be user:<id> or group:<id>")
        with self._database.session() as session:
            self._require_document(session, document_id)
            result = session.execute(
                delete(document_acl).where(
                    document_acl.c.document_id == document_id,
                    document_acl.c.principal_type == principal_type,
                    document_acl.c.principal_id == principal_id,
                )
            )
            changed = bool(result.rowcount)
            if audit is not None:
                audit.add(
                    session,
                    action="acl_revoke",
                    decision="allowed",
                    reason="admin",
                    trace_id=trace_id,
                    user_id=actor_id,
                    resource_type="document",
                    resource_id=document_id,
                    args={"principal": principal, "changed": changed},
                )
            session.commit()
            return changed

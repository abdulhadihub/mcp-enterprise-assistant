"""Import synthetic tenant data."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select

from .config import Settings
from .db import Database
from .schema import (
    Approval,
    AuditRecord,
    ChatMessage,
    Contact,
    Conversation,
    Document,
    FundingOpportunity,
    Group,
    Organisation,
    Run,
    Span,
    User,
    document_acl,
    user_groups,
)

logger = logging.getLogger(__name__)


def _read_json(path: Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _parse_date(value: str | None) -> datetime:
    if not value:
        return datetime.now(UTC)
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        parsed = datetime.strptime(value, "%Y-%m-%d")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def _validate_users(rows: list[dict[str, Any]]) -> None:
    seen: set[str] = set()
    for row in rows:
        if not row.get("id"):
            raise ValueError("seed user is missing an id")
        if row["id"] in seen:
            raise ValueError(f"duplicate seed user id: {row['id']}")
        seen.add(row["id"])
        if not isinstance(row.get("roles", []), list) or not isinstance(
            row.get("groups", []), list
        ):
            raise ValueError(f"user {row['id']} roles/groups must be lists")


def reset_tenant(session) -> None:  # type: ignore[no-untyped-def]
    session.execute(delete(Approval))
    session.execute(delete(Span))
    session.execute(delete(Run))
    session.execute(delete(ChatMessage))
    session.execute(delete(Conversation))
    session.execute(delete(AuditRecord))
    session.execute(delete(Contact))
    session.execute(delete(FundingOpportunity))
    session.execute(delete(Organisation))
    session.execute(delete(document_acl))
    session.execute(delete(Document))
    session.execute(delete(user_groups))
    session.execute(delete(Group))
    session.execute(delete(User))
    session.flush()


def seed_database(
    database: Database, settings: Settings, *, reset: bool = False
) -> dict[str, int]:
    users_rows = _read_json(settings.users_path)
    crm_raw = _read_json(settings.crm_seed_path)
    sharepoint_raw = _read_json(settings.sharepoint_seed_path)
    _validate_users(users_rows)

    counts = {
        "users": 0,
        "groups": 0,
        "organisations": 0,
        "contacts": 0,
        "funding_opportunities": 0,
        "documents": 0,
    }
    with database.session() as session:
        if reset:
            reset_tenant(session)

        existing_users = {user.id for user in session.scalars(select(User))}
        existing_groups = {group.id for group in session.scalars(select(Group))}

        for row in users_rows:
            if row["id"] in existing_users:
                continue
            session.add(
                User(
                    id=row["id"],
                    external_id=str(row.get("external_id", row["id"])),
                    name=row.get("name", row["id"]),
                    email=row.get("email", ""),
                    roles=list(row.get("roles", [])),
                    active=bool(row.get("active", True)),
                )
            )
            counts["users"] += 1

        group_ids: set[str] = set(existing_groups)
        for row in users_rows:
            for group_id in row.get("groups", []):
                group_ids.add(group_id)
        for group_id in sorted(group_ids):
            group = session.get(Group, group_id)
            if group is None:
                session.add(Group(id=group_id, name=group_id))
                counts["groups"] += 1

        session.flush()
        for row in users_rows:
            user = session.get(User, row["id"])
            assert user is not None
            current = {group.id for group in user.groups}
            for group_id in row.get("groups", []):
                if group_id not in current:
                    group = session.get(Group, group_id)
                    assert group is not None
                    user.groups.append(group)

        for row in crm_raw.get("organisations", []):
            if session.get(Organisation, row["id"]) is None:
                session.add(Organisation(**row))
                counts["organisations"] += 1
        session.flush()
        for row in crm_raw.get("contacts", []):
            if session.get(Contact, row["id"]) is None:
                session.add(Contact(**row))
                counts["contacts"] += 1
        session.flush()
        for row in crm_raw.get("funding_opportunities", []):
            if session.get(FundingOpportunity, row["id"]) is None:
                payload = dict(row)
                payload["amount_eur"] = Decimal(str(payload.get("amount_eur", 0)))
                payload["updated_at"] = _parse_date(payload.get("updated_at"))
                session.add(FundingOpportunity(**payload))
                counts["funding_opportunities"] += 1

        for row in sharepoint_raw.get("documents", []):
            if session.get(Document, row["id"]) is not None:
                continue
            session.add(
                Document(
                    id=row["id"],
                    title=row["title"],
                    content=row["content"],
                )
            )
            session.flush()
            for entry in row.get("acl", []):
                try:
                    principal_type, principal_id = entry.split(":", 1)
                except ValueError as exc:
                    raise ValueError(
                        f"document {row['id']} ACL entry must be user:<id> or group:<id>"
                    ) from exc
                if principal_type not in {"user", "group"}:
                    raise ValueError(
                        f"document {row['id']} has invalid ACL principal {entry!r}"
                    )
                session.execute(
                    document_acl.insert().values(
                        document_id=row["id"],
                        principal_type=principal_type,
                        principal_id=principal_id,
                    )
                )
            counts["documents"] += 1

        session.commit()

    logger.info("seed completed", extra={"event": "seed", **counts})
    return counts

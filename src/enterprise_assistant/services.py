"""Build the runtime services."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy import func, inspect, select

from .approvals import ApprovalService
from .auth import AuthService
from .config import Settings
from .crm import CrmStore
from .db import Database, DatabaseError
from .ratelimit import SlidingWindowLimiter
from .schema import User as UserRow
from .seed import seed_database
from .sharepoint import SharePointStore
from .tracing import AuditLog

logger = logging.getLogger(__name__)


class SchemaMissingError(DatabaseError):
    pass


REQUIRED_TABLES = frozenset(
    {
        "users",
        "groups",
        "user_groups",
        "organisations",
        "contacts",
        "funding_opportunities",
        "documents",
        "document_acl",
        "approvals",
        "cost_reservations",
        "conversations",
        "messages",
        "runs",
        "spans",
        "audit",
    }
)


def missing_tables(database: Database) -> set[str]:
    inspector = inspect(database.engine)
    existing = set(inspector.get_table_names())
    return set(REQUIRED_TABLES) - existing


def readiness_check(database: Database) -> set[str]:
    """Return missing table names after checking connectivity."""

    database.ping()
    return missing_tables(database)


@dataclass
class Services:
    settings: Settings
    database: Database
    auth: AuthService
    audit: AuditLog
    crm: CrmStore
    sharepoint: SharePointStore
    limiter: SlidingWindowLimiter

    @property
    def approvals(self) -> ApprovalService:
        return ApprovalService(self.database, self.audit, self.settings)


def ensure_schema(database: Database, settings: Settings) -> None:
    database.ping()
    if settings.auto_create_schema:
        database.init_schema()
        return
    missing = missing_tables(database)
    if missing:
        raise SchemaMissingError(
            "database schema is incomplete (missing: "
            + ", ".join(sorted(missing))
            + "); run `python -m enterprise_assistant.cli migrate`"
        )


def build_database(settings: Settings, *, create_schema: bool | None = None) -> Database:
    database = Database(settings.database_url)
    if create_schema is None:
        ensure_schema(database, settings)
    elif create_schema:
        database.init_schema()
    return database


def seed_if_empty(database: Database, settings: Settings) -> dict[str, int] | None:
    if not settings.seed_on_empty:
        return None
    with database.session() as session:
        user_count = int(session.scalar(select(func.count()).select_from(UserRow)) or 0)
    if user_count > 0:
        return None
    missing = [
        path
        for path in (
            settings.users_path,
            settings.crm_seed_path,
            settings.sharepoint_seed_path,
        )
        if not path.exists()
    ]
    if missing:
        logger.warning(
            "seed files missing; starting with an empty tenant",
            extra={"event": "seed_skipped", "missing": [str(path) for path in missing]},
        )
        return None
    return seed_database(database, settings)


def build_services(
    settings: Settings,
    *,
    database: Database | None = None,
    seed: bool = True,
) -> Services:
    database = database or build_database(settings)
    if seed:
        seeded = seed_if_empty(database, settings)
        if seeded:
            logger.info("seeded synthetic tenant", extra={"event": "seeded", **seeded})
    audit = AuditLog(database, redact_pii=settings.redact_pii)
    return Services(
        settings=settings,
        database=database,
        auth=AuthService(settings, database),
        audit=audit,
        crm=CrmStore(database),
        sharepoint=SharePointStore(database),
        limiter=SlidingWindowLimiter(),
    )

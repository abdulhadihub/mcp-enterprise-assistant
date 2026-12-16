"""Research CRM access rules and queries."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .db import Database
from .models import User
from .schema import Contact, FundingOpportunity, Organisation
from .tracing import iso_z

MANAGER_ROLE = "research_manager"
RESEARCHER_ROLE = "researcher"
STAGES = frozenset(
    {"prospect", "outreach", "proposal", "submitted", "awarded", "declined"}
)
TERMINAL_STAGES = frozenset({"awarded", "declined"})


class NotFound(Exception):
    def __init__(self, reason: str = "not_found") -> None:
        super().__init__(reason)
        self.reason = reason


class Forbidden(Exception):
    def __init__(self, reason: str = "forbidden") -> None:
        super().__init__(reason)
        self.reason = reason


class InvalidStage(ValueError):
    pass


def is_manager(user: User) -> bool:
    return user.has_role(MANAGER_ROLE)


def organisation_visible(user: User, organisation: Organisation) -> bool:
    if is_manager(user):
        return True
    return user.has_role(RESEARCHER_ROLE) and organisation.owner_id == user.id


def funding_visible(user: User, funding: FundingOpportunity) -> bool:
    if is_manager(user):
        return True
    return user.has_role(RESEARCHER_ROLE) and funding.owner_id == user.id


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _clamp(limit: int, offset: int, *, max_limit: int = 100) -> tuple[int, int]:
    try:
        limit_int = int(limit)
    except (TypeError, ValueError):
        limit_int = 20
    try:
        offset_int = int(offset)
    except (TypeError, ValueError):
        offset_int = 0
    return max(1, min(limit_int, max_limit)), max(0, min(offset_int, 100_000))


def _contact_dict(contact: Contact, organisation: Organisation) -> dict[str, Any]:
    return {
        "id": contact.id,
        "name": contact.name,
        "email": contact.email,
        "organisation_id": organisation.id,
        "organisation_name": organisation.name,
        "owner_id": organisation.owner_id,
    }


def _funding_dict(
    funding: FundingOpportunity, organisation: Organisation
) -> dict[str, Any]:
    amount = funding.amount_eur
    return {
        "id": funding.id,
        "name": funding.name,
        "organisation_id": organisation.id,
        "organisation_name": organisation.name,
        "owner_id": funding.owner_id,
        "stage": funding.stage,
        "amount_eur": float(amount) if isinstance(amount, Decimal) else amount,
        "updated_at": iso_z(funding.updated_at),
        "version": funding.version,
        "is_active": funding.stage not in TERMINAL_STAGES,
    }


class CrmStore:
    def __init__(self, database: Database) -> None:
        self._database = database

    def _get_organisation(
        self, session: Session, user: User, organisation_id: str
    ) -> Organisation:
        organisation = session.get(Organisation, organisation_id)
        if organisation is None:
            raise NotFound("not_found")
        if not organisation_visible(user, organisation):
            raise NotFound("not_visible")
        return organisation

    def search_contacts(
        self, user: User, query: str, limit: int = 5, offset: int = 0
    ) -> tuple[list[dict[str, Any]], int]:
        limit, offset = _clamp(limit, offset, max_limit=50)
        needle = (query or "").strip().lower()
        if not needle:
            return [], 0
        pattern = f"%{_escape_like(needle)}%"
        search_clause = or_(
            func.lower(Contact.name).like(pattern, escape="\\"),
            func.lower(Contact.email).like(pattern, escape="\\"),
            func.lower(Organisation.name).like(pattern, escape="\\"),
        )
        with self._database.session() as session:
            if is_manager(user):
                visibility = None
            elif user.has_role(RESEARCHER_ROLE):
                visibility = Organisation.owner_id == user.id
            else:
                return [], 0
            base = (
                select(Contact, Organisation)
                .join(Organisation, Contact.organisation_id == Organisation.id)
                .where(search_clause)
            )
            count_base = (
                select(func.count(Contact.id))
                .select_from(Contact)
                .join(Organisation, Contact.organisation_id == Organisation.id)
                .where(search_clause)
            )
            if visibility is not None:
                base = base.where(visibility)
                count_base = count_base.where(visibility)
            total = int(session.scalar(count_base) or 0)
            rows = session.execute(
                base.order_by(Contact.name, Contact.id).offset(offset).limit(limit)
            ).all()
            items = [_contact_dict(contact, organisation) for contact, organisation in rows]
            return items, total

    def get_contact(self, user: User, contact_id: str) -> dict[str, Any]:
        with self._database.session() as session:
            contact = session.get(Contact, contact_id)
            if contact is None:
                raise NotFound("not_found")
            organisation = session.get(Organisation, contact.organisation_id)
            if organisation is None:
                raise NotFound("not_found")
            if not organisation_visible(user, organisation):
                raise NotFound("not_visible")
            return _contact_dict(contact, organisation)

    def list_funding_opportunities(
        self,
        user: User,
        organisation_id: str | None = None,
        stage: str | None = None,
        owner_id: str | None = None,
        active_only: bool = False,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        limit, offset = _clamp(limit, offset)
        if stage is not None and stage not in STAGES:
            raise InvalidStage(stage)
        with self._database.session() as session:
            if organisation_id is not None:
                self._get_organisation(session, user, organisation_id)
            conditions = []
            if organisation_id is not None:
                conditions.append(FundingOpportunity.organisation_id == organisation_id)
            if stage is not None:
                conditions.append(FundingOpportunity.stage == stage)
            if owner_id is not None:
                conditions.append(FundingOpportunity.owner_id == owner_id)
            if active_only:
                conditions.append(FundingOpportunity.stage.notin_(TERMINAL_STAGES))
            statement = select(FundingOpportunity, Organisation).join(
                Organisation, FundingOpportunity.organisation_id == Organisation.id
            )
            count_statement = (
                select(func.count(FundingOpportunity.id))
                .select_from(FundingOpportunity)
                .join(
                    Organisation,
                    FundingOpportunity.organisation_id == Organisation.id,
                )
            )
            if not is_manager(user):
                if not user.has_role(RESEARCHER_ROLE):
                    return [], 0
                conditions.append(FundingOpportunity.owner_id == user.id)
            if conditions:
                statement = statement.where(*conditions)
                count_statement = count_statement.where(*conditions)
            total = int(session.scalar(count_statement) or 0)
            rows = session.execute(
                statement.order_by(
                    FundingOpportunity.updated_at.desc(), FundingOpportunity.id
                )
                .offset(offset)
                .limit(limit)
            ).all()
            items = [
                _funding_dict(funding, organisation)
                for funding, organisation in rows
            ]
            return items, total

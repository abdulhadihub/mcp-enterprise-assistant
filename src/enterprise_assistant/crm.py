"""In-memory stand-in for a CRM.

This module owns BOTH the data access and the authorization policy for CRM
records. In the real system the data would come from the CRM REST API; the
permission rules would mirror the CRM's roles and record ownership.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import User

MANAGER_ROLE = "sales_manager"
SALES_ROLE = "sales_rep"
STAGES = frozenset({"discovery", "qualification", "proposal", "negotiation", "won", "lost"})


class NotFound(Exception):
    """The record does not exist, or the caller is not allowed to see it.

    The reason is kept for the audit log only. Callers should return a generic
    "not found" to the model so that access is not used as an existence oracle.
    """

    def __init__(self, reason: str = "not_found") -> None:
        super().__init__(reason)
        self.reason = reason


class Forbidden(Exception):
    def __init__(self, reason: str = "forbidden") -> None:
        super().__init__(reason)
        self.reason = reason


class InvalidStage(ValueError):
    pass


@dataclass(frozen=True)
class Account:
    id: str
    name: str
    owner_id: str
    region: str


@dataclass(frozen=True)
class Contact:
    id: str
    name: str
    email: str
    account_id: str


@dataclass(frozen=True)
class Opportunity:
    id: str
    name: str
    account_id: str
    owner_id: str
    stage: str
    amount_eur: float
    updated_at: str


class CrmStore:
    def __init__(
        self,
        accounts: list[Account],
        contacts: list[Contact],
        opportunities: list[Opportunity],
    ) -> None:
        self._accounts = {a.id: a for a in accounts}
        self._contacts = {c.id: c for c in contacts}
        self._opportunities = {o.id: o for o in opportunities}

    @classmethod
    def from_file(cls, path: Path) -> "CrmStore":
        raw: dict[str, Any] = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(
            accounts=[Account(**row) for row in raw["accounts"]],
            contacts=[Contact(**row) for row in raw["contacts"]],
            opportunities=[Opportunity(**row) for row in raw["opportunities"]],
        )

    # ------------------------------------------------------------------ policy

    @staticmethod
    def is_manager(user: User) -> bool:
        return user.has_role(MANAGER_ROLE)

    def _account_visible(self, user: User, account: Account) -> bool:
        if self.is_manager(user):
            return True
        if user.has_role(SALES_ROLE):
            return account.owner_id == user.id
        return False

    def _opportunity_visible(self, user: User, opportunity: Opportunity) -> bool:
        if self.is_manager(user):
            return True
        return user.has_role(SALES_ROLE) and opportunity.owner_id == user.id

    def _account_or_404(self, user: User, account_id: str) -> Account:
        account = self._accounts.get(account_id)
        if account is None:
            raise NotFound("not_found")
        if not self._account_visible(user, account):
            raise NotFound("not_visible")
        return account

    def _opportunity_or_404(self, user: User, opportunity_id: str) -> Opportunity:
        opportunity = self._opportunities.get(opportunity_id)
        if opportunity is None:
            raise NotFound("not_found")
        if not self._opportunity_visible(user, opportunity):
            raise NotFound("not_visible")
        return opportunity

    # ------------------------------------------------------------------- reads

    def _contact_dict(self, contact: Contact) -> dict[str, Any]:
        account = self._accounts[contact.account_id]
        return {
            "id": contact.id,
            "name": contact.name,
            "email": contact.email,
            "account_id": account.id,
            "account_name": account.name,
            "owner_id": account.owner_id,
        }

    def _opportunity_dict(self, opportunity: Opportunity) -> dict[str, Any]:
        account = self._accounts[opportunity.account_id]
        return {
            "id": opportunity.id,
            "name": opportunity.name,
            "account_id": account.id,
            "account_name": account.name,
            "owner_id": opportunity.owner_id,
            "stage": opportunity.stage,
            "amount_eur": opportunity.amount_eur,
            "updated_at": opportunity.updated_at,
            "is_open": opportunity.stage not in {"won", "lost"},
        }

    def search_contacts(self, user: User, query: str, limit: int = 5) -> list[dict[str, Any]]:
        needle = query.strip().lower()
        if not needle:
            return []
        results: list[dict[str, Any]] = []
        for contact in self._contacts.values():
            account = self._accounts[contact.account_id]
            if not self._account_visible(user, account):
                continue
            haystack = f"{contact.name} {contact.email} {account.name}".lower()
            if needle in haystack:
                results.append(self._contact_dict(contact))
        results.sort(key=lambda item: item["name"])
        return results[: max(1, min(limit, 20))]

    def get_contact(self, user: User, contact_id: str) -> dict[str, Any]:
        contact = self._contacts.get(contact_id)
        if contact is None:
            raise NotFound("not_found")
        account = self._accounts[contact.account_id]
        if not self._account_visible(user, account):
            raise NotFound("not_visible")
        return self._contact_dict(contact)

    def list_opportunities(
        self, user: User, account_id: str | None = None, stage: str | None = None
    ) -> list[dict[str, Any]]:
        if account_id is not None:
            self._account_or_404(user, account_id)
        if stage is not None and stage not in STAGES:
            raise InvalidStage(stage)

        results = [
            self._opportunity_dict(opportunity)
            for opportunity in self._opportunities.values()
            if self._opportunity_visible(user, opportunity)
            and (account_id is None or opportunity.account_id == account_id)
            and (stage is None or opportunity.stage == stage)
        ]
        results.sort(key=lambda item: item["updated_at"], reverse=True)
        return results

    # ------------------------------------------------------------------ writes

    def update_opportunity_stage(self, user: User, opportunity_id: str, stage: str) -> dict[str, Any]:
        if stage not in STAGES:
            raise InvalidStage(stage)
        opportunity = self._opportunity_or_404(user, opportunity_id)
        if not self.is_manager(user) and not (
            user.has_role(SALES_ROLE) and opportunity.owner_id == user.id
        ):
            raise Forbidden("not_owner")
        updated = replace(
            opportunity,
            stage=stage,
            updated_at=datetime.now(timezone.utc).date().isoformat(),
        )
        self._opportunities[opportunity_id] = updated
        return self._opportunity_dict(updated)

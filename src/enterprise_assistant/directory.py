"""Users and groups in the database."""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .db import Database
from .models import User as UserModel
from .schema import Group, User
from .tracing import AuditLog


class DirectoryError(Exception):
    pass


class UserNotFound(DirectoryError):
    pass


class GroupNotFound(DirectoryError):
    pass


class DuplicateUser(DirectoryError):
    pass


class DuplicateExternalId(DirectoryError):
    pass


def user_to_model(row: User) -> UserModel:
    return UserModel(
        id=row.id,
        external_id=row.external_id,
        name=row.name,
        email=row.email,
        roles=frozenset(row.roles or []),
        groups=frozenset(group.id for group in row.groups),
        active=row.active,
    )


def find_user_by_subject(session: Session, subject: str) -> User | None:
    return session.scalar(select(User).where(User.external_id == subject))


class Directory:
    def __init__(self, database: Database) -> None:
        self._database = database

    def resolve_subject(self, subject: str) -> UserModel | None:
        with self._database.session() as session:
            row = find_user_by_subject(session, subject)
            return user_to_model(row) if row is not None else None

    def get(self, user_id: str) -> UserModel:
        with self._database.session() as session:
            row = session.get(User, user_id)
            if row is None:
                raise UserNotFound(user_id)
            return user_to_model(row)

    def list_users(self) -> list[UserModel]:
        with self._database.session() as session:
            return [
                user_to_model(row)
                for row in session.scalars(select(User).order_by(User.id))
            ]

    def list_groups(self) -> list[dict[str, object]]:
        with self._database.session() as session:
            rows = session.scalars(select(Group).order_by(Group.id))
            return [
                {
                    "id": group.id,
                    "name": group.name,
                    "description": group.description,
                    "members": sorted(member.id for member in group.users),
                }
                for group in rows
            ]

    def create_user(
        self,
        *,
        id: str,
        name: str,
        email: str = "",
        roles: Iterable[str] = (),
        groups: Iterable[str] = (),
        external_id: str | None = None,
        active: bool = True,
        audit: AuditLog | None = None,
        actor_id: str | None = None,
        trace_id: str = "",
    ) -> UserModel:
        with self._database.session() as session:
            if session.get(User, id) is not None:
                raise DuplicateUser(id)
            row = User(
                id=id,
                external_id=external_id or id,
                name=name,
                email=email,
                roles=sorted(set(roles)),
                active=active,
            )
            for group_id in groups:
                group = session.get(Group, group_id)
                if group is None:
                    raise GroupNotFound(group_id)
                row.groups.append(group)
            session.add(row)
            if audit is not None:
                audit.add(
                    session,
                    action="user_created",
                    decision="allowed",
                    reason="admin",
                    trace_id=trace_id,
                    user_id=actor_id,
                    resource_type="user",
                    resource_id=id,
                    args={"roles": row.roles, "groups": sorted(set(groups))},
                )
            try:
                session.commit()
            except IntegrityError as exc:
                session.rollback()
                raise DuplicateExternalId("external_id already in use") from exc
            return user_to_model(row)

    def update_user(
        self,
        user_id: str,
        *,
        name: str | None = None,
        email: str | None = None,
        roles: Iterable[str] | None = None,
        groups: Iterable[str] | None = None,
        external_id: str | None = None,
        active: bool | None = None,
        audit: AuditLog | None = None,
        actor_id: str | None = None,
        trace_id: str = "",
    ) -> UserModel:
        changed: list[str] = []
        with self._database.session() as session:
            row = session.get(User, user_id)
            if row is None:
                raise UserNotFound(user_id)
            if name is not None:
                row.name = name
                changed.append("name")
            if email is not None:
                row.email = email
                changed.append("email")
            if roles is not None:
                row.roles = sorted(set(roles))
                changed.append("roles")
            if external_id is not None:
                row.external_id = external_id
                changed.append("external_id")
            if active is not None:
                row.active = active
                changed.append("active")
            if groups is not None:
                resolved = []
                for group_id in groups:
                    group = session.get(Group, group_id)
                    if group is None:
                        raise GroupNotFound(group_id)
                    resolved.append(group)
                row.groups = resolved
                changed.append("groups")
            if audit is not None:
                audit.add(
                    session,
                    action="user_updated",
                    decision="allowed",
                    reason="admin",
                    trace_id=trace_id,
                    user_id=actor_id,
                    resource_type="user",
                    resource_id=user_id,
                    args={"changed": sorted(set(changed))},
                )
            try:
                session.commit()
            except IntegrityError as exc:
                session.rollback()
                raise DuplicateExternalId("external_id already in use") from exc
            return user_to_model(row)

    def create_group(
        self,
        *,
        id: str,
        name: str | None = None,
        description: str = "",
        audit: AuditLog | None = None,
        actor_id: str | None = None,
        trace_id: str = "",
    ) -> dict:
        with self._database.session() as session:
            if session.get(Group, id) is not None:
                raise DirectoryError(f"group already exists: {id}")
            group = Group(id=id, name=name or id, description=description)
            session.add(group)
            if audit is not None:
                audit.add(
                    session,
                    action="group_created",
                    decision="allowed",
                    reason="admin",
                    trace_id=trace_id,
                    user_id=actor_id,
                    resource_type="group",
                    resource_id=id,
                )
            session.commit()
            return {"id": group.id, "name": group.name, "description": group.description}

    def add_group_member(
        self,
        group_id: str,
        user_id: str,
        *,
        audit: AuditLog | None = None,
        actor_id: str | None = None,
        trace_id: str = "",
    ) -> bool:
        with self._database.session() as session:
            group = session.get(Group, group_id)
            if group is None:
                raise GroupNotFound(group_id)
            user = session.get(User, user_id)
            if user is None:
                raise UserNotFound(user_id)
            changed = user not in group.users
            if changed:
                group.users.append(user)
            if audit is not None:
                audit.add(
                    session,
                    action="group_member_added",
                    decision="allowed",
                    reason="admin",
                    trace_id=trace_id,
                    user_id=actor_id,
                    resource_type="group",
                    resource_id=group_id,
                    args={"user_id": user_id, "changed": changed},
                )
            session.commit()
            return changed

    def remove_group_member(
        self,
        group_id: str,
        user_id: str,
        *,
        audit: AuditLog | None = None,
        actor_id: str | None = None,
        trace_id: str = "",
    ) -> bool:
        with self._database.session() as session:
            group = session.get(Group, group_id)
            if group is None:
                raise GroupNotFound(group_id)
            user = session.get(User, user_id)
            if user is None:
                raise UserNotFound(user_id)
            changed = user in group.users
            if changed:
                group.users.remove(user)
            if audit is not None:
                audit.add(
                    session,
                    action="group_member_removed",
                    decision="allowed",
                    reason="admin",
                    trace_id=trace_id,
                    user_id=actor_id,
                    resource_type="group",
                    resource_id=group_id,
                    args={"user_id": user_id, "changed": changed},
                )
            session.commit()
            return changed

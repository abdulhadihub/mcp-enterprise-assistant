"""Dev token minting/verification.

In production these JWTs are issued by the identity provider (Entra ID / OIDC).
The server would fetch the public keys (JWKS) and validate the same claims.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import jwt

from .config import Settings
from .models import User

ALGORITHM = "HS256"


class AuthError(Exception):
    """The caller could not be authenticated."""


def load_users(path: Path) -> dict[str, User]:
    rows: list[dict[str, Any]] = json.loads(Path(path).read_text(encoding="utf-8"))
    users: dict[str, User] = {}
    for row in rows:
        users[row["id"]] = User(
            id=row["id"],
            name=row.get("name", row["id"]),
            email=row.get("email", ""),
            roles=frozenset(row.get("roles", [])),
            groups=frozenset(row.get("groups", [])),
        )
    return users


def mint_token(
    user: User,
    settings: Settings,
    *,
    ttl_minutes: int = 60,
    now: datetime | None = None,
) -> str:
    """Create a short-lived demo JWT for ``user``."""

    issued_at = now or datetime.now(timezone.utc)
    payload: dict[str, Any] = {
        "sub": user.id,
        "name": user.name,
        "email": user.email,
        "roles": sorted(user.roles),
        "groups": sorted(user.groups),
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
        "iat": int(issued_at.timestamp()),
        "exp": int((issued_at + timedelta(minutes=ttl_minutes)).timestamp()),
        "jti": uuid.uuid4().hex,
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=ALGORITHM)


def verify_token(token: str, settings: Settings) -> User:
    """Validate signature, issuer, audience and expiry, then return the user."""

    try:
        payload: dict[str, Any] = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[ALGORITHM],
            audience=settings.jwt_audience,
            issuer=settings.jwt_issuer,
            options={"require": ["exp", "iat", "iss", "aud", "sub"]},
        )
    except jwt.PyJWTError as exc:
        raise AuthError(str(exc)) from exc

    subject = payload.get("sub")
    if not isinstance(subject, str) or not subject:
        raise AuthError("token has no subject")

    return User(
        id=subject,
        name=str(payload.get("name", subject)),
        email=str(payload.get("email", "")),
        roles=frozenset(str(r) for r in payload.get("roles", [])),
        groups=frozenset(str(g) for g in payload.get("groups", [])),
    )

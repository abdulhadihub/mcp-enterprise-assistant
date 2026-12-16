"""Token checks and database user lookup."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

import jwt

from .config import ConfigError, Settings
from .db import Database
from .directory import find_user_by_subject, user_to_model
from .models import User

DEV_ALGORITHM = "HS256"


class AuthError(Exception):
    """The caller could not be authenticated."""


@dataclass(frozen=True)
class Identity:
    subject: str
    name: str = ""
    email: str = ""


class TokenVerifier(Protocol):
    def verify(self, token: str) -> Identity: ...


class DevTokenVerifier:
    def __init__(self, settings: Settings) -> None:
        if not settings.jwt_secret:
            raise ConfigError("dev auth requires ASSISTANT_JWT_SECRET")
        self._settings = settings

    def verify(self, token: str) -> Identity:
        try:
            payload: dict[str, Any] = jwt.decode(
                token,
                self._settings.jwt_secret,
                algorithms=[DEV_ALGORITHM],
                audience=self._settings.jwt_audience,
                issuer=self._settings.jwt_issuer,
                leeway=self._settings.jwt_leeway_seconds,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
        except jwt.PyJWTError as exc:
            raise AuthError(str(exc)) from exc
        return _identity_from_payload(payload, "sub", "name", "email")


class OidcTokenVerifier:
    def __init__(self, settings: Settings) -> None:
        if not settings.oidc_jwks_url or not settings.oidc_issuer or not settings.oidc_audience:
            raise ConfigError("OIDC auth requires JWKS URL, issuer and audience")
        forbidden = [algorithm for algorithm in settings.oidc_algorithms if algorithm.lower() == "none"]
        if forbidden:
            raise ConfigError("the 'none' JWT algorithm is not allowed")
        self._settings = settings
        self._jwks = jwt.PyJWKClient(
            settings.oidc_jwks_url,
            cache_keys=True,
            cache_jwk_set=True,
            lifespan=settings.oidc_jwks_cache_seconds,
            timeout=10,
        )

    def verify(self, token: str) -> Identity:
        try:
            signing_key = self._jwks.get_signing_key_from_jwt(token).key
            payload: dict[str, Any] = jwt.decode(
                token,
                signing_key,
                algorithms=list(self._settings.oidc_algorithms),
                audience=self._settings.oidc_audience,
                issuer=self._settings.oidc_issuer,
                leeway=self._settings.jwt_leeway_seconds,
                options={"require": ["exp", "iss", "aud", "sub"]},
            )
        except (jwt.PyJWTError, jwt.PyJWKClientError, OSError, ValueError) as exc:
            raise AuthError(str(exc)) from exc
        return _identity_from_payload(
            payload,
            self._settings.oidc_subject_claim,
            self._settings.oidc_name_claim,
            self._settings.oidc_email_claim,
        )


def _identity_from_payload(
    payload: dict[str, Any], subject_claim: str, name_claim: str, email_claim: str
) -> Identity:
    subject = payload.get(subject_claim)
    if not isinstance(subject, str) or not subject:
        raise AuthError("token has no usable subject claim")
    name = payload.get(name_claim)
    email = payload.get(email_claim)
    return Identity(
        subject=subject,
        name=str(name) if isinstance(name, str) and name else "",
        email=str(email) if isinstance(email, str) and email else "",
    )


def build_verifier(settings: Settings) -> TokenVerifier:
    if settings.auth_mode == "oidc":
        return OidcTokenVerifier(settings)
    if settings.auth_mode == "dev":
        return DevTokenVerifier(settings)
    raise ConfigError(f"unknown auth mode: {settings.auth_mode}")


class AuthService:
    def __init__(self, settings: Settings, database: Database) -> None:
        self._settings = settings
        self._database = database
        self._verifier = build_verifier(settings)

    def authenticate(self, token: str) -> User:
        """Verify a token and resolve the active local user it identifies."""

        identity = self._verifier.verify(token)
        with self._database.session() as session:
            row = find_user_by_subject(session, identity.subject)
            if row is None or not row.active:
                raise AuthError("token subject is not an active user")
            user = user_to_model(row)
        return user

    def mint_token(
        self,
        user: User,
        *,
        ttl_minutes: int = 15,
        now: datetime | None = None,
    ) -> str:
        if self._settings.auth_mode != "dev":
            raise AuthError("development tokens can only be minted in dev auth mode")
        return mint_token(user, self._settings, ttl_minutes=ttl_minutes, now=now)


def mint_token(
    user: User,
    settings: Settings,
    *,
    ttl_minutes: int = 15,
    now: datetime | None = None,
) -> str:
    """Create a short-lived HS256 token for local development and tests."""

    if settings.auth_mode != "dev":
        raise AuthError("development tokens can only be minted in dev auth mode")
    issued_at = now or datetime.now(UTC)
    payload: dict[str, Any] = {
        "sub": user.token_subject,
        "name": user.name,
        "email": user.email,
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
        "iat": int(issued_at.timestamp()),
        "exp": int((issued_at + timedelta(minutes=ttl_minutes)).timestamp()),
        "jti": uuid.uuid4().hex,
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=DEV_ALGORITHM)


def verify_token(token: str, settings: Settings) -> Identity:
    """Verify a token without touching the user database (useful for tests)."""

    return build_verifier(settings).verify(token)

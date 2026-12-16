from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from enterprise_assistant.auth import (
    AuthError,
    AuthService,
    Identity,
    mint_token,
    verify_token,
)
from enterprise_assistant.models import User
from tests.fakes import JwksServer


def test_mint_and_verify_returns_the_token_subject(settings, users):
    token = mint_token(users["u_alice"], settings)
    identity = verify_token(token, settings)
    assert identity == Identity(
        subject="u_alice", name="Alice Martin", email="alice@example.test"
    )


def test_expired_token_is_rejected(settings, users):
    old_now = datetime.now(UTC) - timedelta(hours=2)
    token = mint_token(users["u_alice"], settings, ttl_minutes=1, now=old_now)
    with pytest.raises(AuthError):
        verify_token(token, settings)


def test_wrong_audience_is_rejected(settings, users):
    token = mint_token(users["u_alice"], settings)
    other = replace(settings, jwt_audience="some-other-service")
    with pytest.raises(AuthError):
        verify_token(token, other)


def test_tampered_token_is_rejected(settings, users):
    token = mint_token(users["u_alice"], settings)
    replacement = "A" if token[-1] != "A" else "B"
    with pytest.raises(AuthError):
        verify_token(token[:-1] + replacement, settings)


def test_token_signed_with_another_secret_is_rejected(settings, users):
    token = mint_token(users["u_alice"], settings)
    other = replace(settings, jwt_secret="a-completely-different-secret-0123456789")
    with pytest.raises(AuthError):
        verify_token(token, other)


def test_roles_and_groups_come_from_the_database_not_the_token(services, settings, users):
    auth = AuthService(settings, services.database)
    token = mint_token(users["u_alice"], settings)
    user = auth.authenticate(token)
    assert user.roles == frozenset({"researcher"})
    assert user.groups == frozenset({"research", "emea"})

    # A directory change takes effect immediately without minting a new token.
    from enterprise_assistant.directory import Directory

    Directory(services.database).update_user("u_alice", roles=["admin"], groups=["research"])
    updated = auth.authenticate(token)
    assert "admin" in updated.roles
    assert updated.groups == frozenset({"research"})


def test_unknown_or_inactive_users_are_rejected(services, settings):
    auth = AuthService(settings, services.database)
    ghost = User(id="ghost", external_id="ghost", name="Ghost")
    with pytest.raises(AuthError):
        auth.authenticate(mint_token(ghost, settings))

    from enterprise_assistant.directory import Directory

    directory = Directory(services.database)
    dave = directory.get("u_dave")
    token = mint_token(dave, settings)
    directory.update_user("u_dave", active=False)
    with pytest.raises(AuthError):
        auth.authenticate(token)


def test_oidc_token_is_verified_through_jwks(services, settings, users):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = RSAAlgorithm.to_jwk(private_key.public_key(), as_dict=True)
    jwk.update({"kid": "test-key", "alg": "RS256", "use": "sig"})
    jwks = JwksServer({"keys": [jwk]})
    try:
        oidc_settings = replace(
            settings,
            auth_mode="oidc",
            jwt_secret="",
            oidc_jwks_url=jwks.url,
            oidc_issuer="https://issuer.example.test",
            oidc_audience="assistant-api",
            oidc_algorithms=("RS256",),
        )
        from enterprise_assistant.directory import Directory

        Directory(services.database).update_user("u_alice", external_id="oidc-subject-1")
        now = int(datetime.now(UTC).timestamp())
        token = jwt.encode(
            {
                "sub": "oidc-subject-1",
                "iss": oidc_settings.oidc_issuer,
                "aud": "assistant-api",
                "iat": now,
                "exp": now + 300,
                "name": "Alice via OIDC",
                "email": "alice@example.test",
            },
            private_key,
            algorithm="RS256",
            headers={"kid": "test-key"},
        )
        auth = AuthService(oidc_settings, services.database)
        user = auth.authenticate(token)
        assert user.id == "u_alice"
        assert user.roles == frozenset({"researcher"})

        bad_audience = jwt.encode(
            {
                "sub": "oidc-subject-1",
                "iss": oidc_settings.oidc_issuer,
                "aud": "another-api",
                "iat": now,
                "exp": now + 300,
            },
            private_key,
            algorithm="RS256",
            headers={"kid": "test-key"},
        )
        with pytest.raises(AuthError):
            auth.authenticate(bad_audience)

        unknown_subject = jwt.encode(
            {
                "sub": "not-in-directory",
                "iss": oidc_settings.oidc_issuer,
                "aud": "assistant-api",
                "iat": now,
                "exp": now + 300,
            },
            private_key,
            algorithm="RS256",
            headers={"kid": "test-key"},
        )
        with pytest.raises(AuthError):
            auth.authenticate(unknown_subject)

        other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        unknown_kid = jwt.encode(
            {
                "sub": "oidc-subject-1",
                "iss": oidc_settings.oidc_issuer,
                "aud": "assistant-api",
                "iat": now,
                "exp": now + 300,
            },
            other_key,
            algorithm="RS256",
            headers={"kid": "unknown-key"},
        )
        with pytest.raises(AuthError):
            auth.authenticate(unknown_kid)
    finally:
        jwks.close()

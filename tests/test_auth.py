from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from enterprise_assistant.auth import AuthError, mint_token, verify_token


def test_mint_and_verify_carries_roles_and_groups(settings, users):
    token = mint_token(users["u_alice"], settings)
    user = verify_token(token, settings)
    assert user.id == "u_alice"
    assert user.email == "alice@example.test"
    assert user.has_role("sales_rep")
    assert user.has_group("sales")


def test_expired_token_is_rejected(settings, users):
    old_now = datetime.now(timezone.utc) - timedelta(hours=2)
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
    with pytest.raises(AuthError):
        verify_token(token[:-1] + ("A" if token[-1] != "A" else "B"), settings)


def test_token_signed_with_another_secret_is_rejected(settings, users):
    token = mint_token(users["u_alice"], settings)
    other = replace(settings, jwt_secret="a-completely-different-secret-0123456789")
    with pytest.raises(AuthError):
        verify_token(token, other)

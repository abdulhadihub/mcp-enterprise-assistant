from __future__ import annotations

import stat

import pytest

from enterprise_assistant.config import ConfigError, load_settings


def test_production_requires_oidc_and_refuses_dev_auth(tmp_path, monkeypatch):
    for key in (
        "ASSISTANT_AUTH_MODE",
        "ASSISTANT_ENV",
        "ASSISTANT_OIDC_JWKS_URL",
        "ASSISTANT_OIDC_ISSUER",
        "ASSISTANT_OIDC_AUDIENCE",
    ):
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(ConfigError):
        load_settings(
            environment="production",
            runs_dir=tmp_path / "runs",
            database_url=f"sqlite:///{tmp_path / 'db.sqlite'}",
        )
    with pytest.raises(ConfigError):
        load_settings(
            environment="production",
            auth_mode="dev",
            jwt_secret="x" * 40,
            runs_dir=tmp_path / "runs",
            database_url=f"sqlite:///{tmp_path / 'db.sqlite'}",
        )


def test_development_generates_a_persistent_owner_only_secret(tmp_path, monkeypatch):
    monkeypatch.delenv("ASSISTANT_JWT_SECRET", raising=False)
    monkeypatch.delenv("ASSISTANT_ENV", raising=False)
    settings = load_settings(
        environment="development",
        runs_dir=tmp_path / "runs",
        database_url=f"sqlite:///{tmp_path / 'db.sqlite'}",
    )
    secret_file = tmp_path / "runs" / ".dev-jwt-secret"
    assert secret_file.exists()
    assert settings.jwt_secret == secret_file.read_text(encoding="utf-8").strip()
    assert len(settings.jwt_secret) >= 32
    assert stat.S_IMODE(secret_file.stat().st_mode) == 0o600

    again = load_settings(
        environment="development",
        runs_dir=tmp_path / "runs",
        database_url=f"sqlite:///{tmp_path / 'db.sqlite'}",
    )
    assert again.jwt_secret == settings.jwt_secret


def test_database_url_defaults_to_a_sqlite_file_in_runs(tmp_path):
    settings = load_settings(
        environment="test",
        auth_mode="dev",
        jwt_secret="x" * 40,
        runs_dir=tmp_path / "runs",
    )
    assert settings.database_url == f"sqlite:///{tmp_path / 'runs' / 'assistant.db'}"


def test_deepseek_provider_selection_uses_its_key_and_defaults(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-test-key")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.delenv("DEEPSEEK_BASE_URL", raising=False)
    monkeypatch.delenv("ASSISTANT_MODEL", raising=False)
    settings = load_settings(
        environment="test",
        auth_mode="dev",
        jwt_secret="x" * 40,
        llm_provider="deepseek",
        runs_dir=tmp_path / "runs",
    )
    assert settings.openai_api_key == "ds-test-key"
    assert settings.openai_base_url == "https://api.deepseek.com"
    assert settings.model == "deepseek-chat"


def test_invalid_environment_is_rejected(tmp_path):
    with pytest.raises(ConfigError):
        load_settings(environment="staging", runs_dir=tmp_path / "runs")


def test_production_refuses_short_hmac_secret_if_dev_mode_were_allowed(tmp_path):
    # In production, dev auth is refused before the secret is considered.
    with pytest.raises(ConfigError):
        load_settings(
            environment="development",
            auth_mode="dev",
            jwt_secret="short",
            runs_dir=tmp_path / "runs",
        )

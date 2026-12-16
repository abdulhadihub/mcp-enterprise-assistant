from __future__ import annotations

from dataclasses import replace

import pytest

from enterprise_assistant.auth import mint_token
from enterprise_assistant.config import REPO_ROOT, load_settings
from enterprise_assistant.directory import Directory
from enterprise_assistant.local_server import run_local_server
from enterprise_assistant.services import Services, build_services
from tests.fakes import FakeOpenAI

TEST_SECRET = "test-only-secret-0123456789-abcdefghijklmnopqrstuvwxyz"


@pytest.fixture
def settings(tmp_path):
    return load_settings(
        environment="test",
        auth_mode="dev",
        jwt_secret=TEST_SECRET,
        runs_dir=tmp_path / "runs",
        data_dir=REPO_ROOT / "data",
        database_url=f"sqlite:///{tmp_path / 'runs' / 'assistant.db'}",
        auto_create_schema=True,
        seed_on_empty=True,
        log_level="WARNING",
        log_json=False,
        llm_max_retries=0,
        llm_retry_base_delay_seconds=0.0,
        max_cost_usd_per_run=1.0,
        max_tokens_per_run=100000,
        max_steps=8,
        max_tool_calls_per_step=4,
        max_total_tool_calls=12,
        max_tool_result_chars=12000,
        max_repeated_tool_calls=2,
        chat_rate_limit_per_minute=1000,
        tool_rate_limit_per_minute=10000,
        daily_cost_limit_usd=0.0,
    )


@pytest.fixture
def services(settings):
    service = build_services(settings)
    yield service
    service.database.dispose()


@pytest.fixture
def live(settings, services):
    """A real server subprocess sharing the fixture database."""

    with run_local_server(settings) as url:
        yield replace(settings, mcp_base_url=url)


@pytest.fixture
def users(services):
    directory = Directory(services.database)
    return {user.id: user for user in directory.list_users()}


@pytest.fixture
def token_for(users, settings):
    def make(user_id: str) -> str:
        return mint_token(users[user_id], settings, ttl_minutes=15)

    return make


@pytest.fixture
def fake_llm():
    server = FakeOpenAI()
    yield server
    server.close()


@pytest.fixture
def server_factory(settings, services):
    from contextlib import contextmanager

    @contextmanager
    def _make(**overrides):
        client_settings = replace(settings, **overrides)
        with run_local_server(client_settings) as url:
            yield replace(client_settings, mcp_base_url=url)

    return _make


@pytest.fixture
def active_services(live, services) -> Services:
    return Services(
        settings=live,
        database=services.database,
        auth=services.auth,
        audit=services.audit,
        crm=services.crm,
        sharepoint=services.sharepoint,
        limiter=services.limiter,
    )

from __future__ import annotations

from dataclasses import replace

import pytest

from enterprise_assistant.auth import load_users, mint_token
from enterprise_assistant.config import load_settings
from enterprise_assistant.local_server import run_local_server


@pytest.fixture
def settings(tmp_path):
    return replace(load_settings(), runs_dir=tmp_path / "runs")


@pytest.fixture(scope="session")
def users():
    return load_users(load_settings().users_path)


@pytest.fixture
def live(settings):
    """A fresh server process, with the agent settings pointed at it."""

    with run_local_server(settings) as url:
        yield replace(settings, mcp_base_url=url)


@pytest.fixture
def token_for(users, settings):
    def make(user_id: str) -> str:
        return mint_token(users[user_id], settings)

    return make

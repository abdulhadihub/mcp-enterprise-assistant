"""Alembic migration helper."""

from __future__ import annotations

import os
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy.engine import make_url


def upgrade_database(database_url: str, *, revision: str = "head") -> None:
    """Apply migrations to ``database_url``."""

    migrations_dir = Path(__file__).resolve().parent / "alembic"
    parsed = make_url(database_url)
    if parsed.get_backend_name() == "sqlite" and parsed.database and parsed.database != ":memory:":
        Path(parsed.database).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
    config = Config()
    config.set_main_option("script_location", str(migrations_dir))
    previous = os.environ.get("ASSISTANT_DATABASE_URL")
    os.environ["ASSISTANT_DATABASE_URL"] = database_url
    try:
        command.upgrade(config, revision)
    finally:
        if previous is None:
            os.environ.pop("ASSISTANT_DATABASE_URL", None)
        else:
            os.environ["ASSISTANT_DATABASE_URL"] = previous

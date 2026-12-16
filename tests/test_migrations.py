from __future__ import annotations

from dataclasses import replace

from sqlalchemy import inspect

from enterprise_assistant.db import Database
from enterprise_assistant.directory import Directory
from enterprise_assistant.migrations import upgrade_database
from enterprise_assistant.services import build_services


def test_alembic_upgrade_creates_the_schema_and_supports_production_mode(tmp_path, settings):
    url = f"sqlite:///{tmp_path / 'migrated.db'}"
    upgrade_database(url)

    database = Database(url)
    tables = set(inspect(database.engine).get_table_names())
    database.dispose()
    assert {"users", "organisations", "contacts", "funding_opportunities", "documents", "document_acl", "approvals", "cost_reservations", "runs", "spans", "audit", "alembic_version"} <= tables

    migrated = replace(
        settings,
        database_url=url,
        auto_create_schema=False,
        seed_on_empty=True,
    )
    services = build_services(migrated)
    try:
        assert {user.id for user in Directory(services.database).list_users()} >= {
            "u_alice",
            "u_admin",
        }
    finally:
        services.database.dispose()


def test_startup_rejects_a_partial_schema(tmp_path, settings):
    import pytest

    from enterprise_assistant.schema import User
    from enterprise_assistant.services import SchemaMissingError, ensure_schema

    url = f"sqlite:///{tmp_path / 'partial.db'}"
    database = Database(url)
    User.__table__.create(database.engine)
    try:
        with pytest.raises(SchemaMissingError) as excinfo:
            ensure_schema(database, replace(settings, auto_create_schema=False))
        assert "missing:" in str(excinfo.value)
    finally:
        database.dispose()

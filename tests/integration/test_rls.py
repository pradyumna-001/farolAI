"""Row-level security proof against real PostgreSQL (issue #5).

The central acceptance criterion: brokerage A cannot read brokerage
B's client — even with a query that omits the tenant filter, because
the guarantee lives in the database, not in application code.
"""

import asyncio
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from tests.integration.conftest import Database


async def _seed_client(database: Database, tenant_id: str, name: str) -> str:
    """Insert a client as owner, under that tenant's context (FORCE RLS)."""
    engine = create_async_engine(database.owner_url)
    client_id = str(uuid.uuid4())
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text("SELECT set_config('app.current_tenant_id', :v, true)"),
                {"v": tenant_id},
            )
            await connection.execute(
                text("INSERT INTO clients (id, tenant_id, name) VALUES (:id, :tenant_id, :name)"),
                {"id": client_id, "tenant_id": tenant_id, "name": name},
            )
    finally:
        await engine.dispose()
    return client_id


async def _as_app(database: Database, tenant_id: str | None) -> AsyncConnection:
    engine = create_async_engine(database.app_url)
    connection = await engine.connect()
    await connection.begin()
    if tenant_id is not None:
        await connection.execute(
            text("SELECT set_config('app.current_tenant_id', :v, true)"),
            {"v": tenant_id},
        )
    return connection


def test_migrations_from_scratch_force_rls_and_safe_app_role(
    database: Database,
) -> None:
    async def check() -> None:
        engine = create_async_engine(database.owner_url)
        try:
            async with engine.connect() as connection:
                forced = (
                    await connection.execute(
                        text(
                            "SELECT relname FROM pg_class "
                            "WHERE relforcerowsecurity AND relnamespace = "
                            "'public'::regnamespace ORDER BY relname"
                        )
                    )
                ).scalars()
                assert list(forced) == [
                    "admin_users",
                    "approval_audit",
                    "approval_requests",
                    "audit_events",
                    "channel_instances",
                    "claims",
                    "client_facts",
                    "clients",
                    "commissions",
                    "conversations",
                    "flow_sessions",
                    "invoices",
                    "llm_calls",
                    "messages",
                    "policies",
                    "renewal_outreach",
                    "tenants",
                ]
                role = (
                    await connection.execute(
                        text(
                            "SELECT rolsuper, rolbypassrls FROM pg_roles "
                            "WHERE rolname = 'farolai_app'"
                        )
                    )
                ).one()
                assert role.rolsuper is False
                assert role.rolbypassrls is False
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_brokerage_a_cannot_read_brokerage_b_client_without_filter(
    database: Database,
) -> None:
    client_a = asyncio.run(_seed_client(database, database.tenant_a, "Client A"))
    client_b = asyncio.run(_seed_client(database, database.tenant_b, "Client B"))

    async def check() -> None:
        connection = await _as_app(database, database.tenant_a)
        try:
            # Deliberately no WHERE tenant_id filter.
            names = (await connection.execute(text("SELECT name FROM clients"))).scalars()
            assert "Client A" in list(names)
            assert "Client B" not in list(names)
            # Even knowing B's exact id, the row is invisible.
            row = (
                await connection.execute(
                    text("SELECT name FROM clients WHERE id = :id"),
                    {"id": client_b},
                )
            ).first()
            assert row is None
            row_a = (
                await connection.execute(
                    text("SELECT name FROM clients WHERE id = :id"),
                    {"id": client_a},
                )
            ).one()
            assert row_a.name == "Client A"
        finally:
            await connection.rollback()
            await connection.close()

    asyncio.run(check())


def test_no_tenant_setting_matches_no_rows(database: Database) -> None:
    asyncio.run(_seed_client(database, database.tenant_a, "Client A2"))

    async def check() -> None:
        connection = await _as_app(database, None)
        try:
            count = (await connection.execute(text("SELECT count(*) FROM clients"))).scalar_one()
            assert count == 0
        finally:
            await connection.rollback()
            await connection.close()

    asyncio.run(check())


def test_cross_tenant_update_delete_and_insert_are_blocked(
    database: Database,
) -> None:
    client_b = asyncio.run(_seed_client(database, database.tenant_b, "Client B2"))

    async def check() -> None:
        connection = await _as_app(database, database.tenant_a)
        try:
            updated = await connection.execute(
                text("UPDATE clients SET name = 'hijacked' WHERE id = :id"),
                {"id": client_b},
            )
            assert updated.rowcount == 0
            deleted = await connection.execute(
                text("DELETE FROM clients WHERE id = :id"), {"id": client_b}
            )
            assert deleted.rowcount == 0
            # WITH CHECK: cannot plant a row in brokerage B either.
            with pytest.raises(DBAPIError):
                async with connection.begin_nested():
                    await connection.execute(
                        text(
                            "INSERT INTO clients (id, tenant_id, name) "
                            "VALUES (gen_random_uuid(), :tenant_id, 'planted')"
                        ),
                        {"tenant_id": database.tenant_b},
                    )
        finally:
            await connection.rollback()
            await connection.close()

    asyncio.run(check())


def test_app_role_cannot_read_admin_users_or_bootstrap(
    database: Database,
) -> None:
    async def check() -> None:
        connection = await _as_app(database, database.tenant_a)
        try:
            with pytest.raises(DBAPIError):
                async with connection.begin_nested():
                    await connection.execute(text("SELECT email, password_hash FROM admin_users"))
            with pytest.raises(DBAPIError):
                async with connection.begin_nested():
                    await connection.execute(
                        text(
                            "SELECT * FROM farolai_bootstrap_tenant"
                            "('X', 'x', 'x@example.com', 'hash')"
                        )
                    )
            # But the narrow login lookup is available to the app role.
            row = (
                await connection.execute(
                    text("SELECT * FROM farolai_login_lookup(:email)"),
                    {"email": database.email_b},
                )
            ).one()
            assert str(row.tenant_id) == database.tenant_b
        finally:
            await connection.rollback()
            await connection.close()

    asyncio.run(check())


def test_migration_downgrade_and_reupgrade_cycle(database: Database) -> None:
    """Migrations roll back to base and re-apply cleanly on a fresh DB."""
    import os
    import subprocess
    import sys
    from pathlib import Path

    async def create_db() -> None:
        engine = create_async_engine(database.owner_url, isolation_level="AUTOCOMMIT")
        try:
            async with engine.connect() as connection:
                await connection.execute(text("CREATE DATABASE farolai_cycle"))
        finally:
            await engine.dispose()

    asyncio.run(create_db())
    cycle_url = database.owner_url.replace("/postgres?", "/farolai_cycle?")
    env = {
        **os.environ,
        "MIGRATION_DATABASE_URL": cycle_url,
        "DATABASE_URL": cycle_url,
    }
    root = Path(__file__).resolve().parents[2]
    for args in (["upgrade", "head"], ["downgrade", "base"], ["upgrade", "head"]):
        result = subprocess.run(
            [sys.executable, "-m", "alembic", *args],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, (args, result.stdout, result.stderr)

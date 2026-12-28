"""Real-PostgreSQL integration fixture.

Spins an ephemeral PostgreSQL (pgserver wheel, no Docker needed), runs
the Alembic migrations from scratch as the owner role, bootstraps two
brokerages, and points the application at the ``farolai_app`` role —
the same role split as production (ADR-001). All passwords are random
per run; nothing here is a stored credential.
"""

import os
import secrets
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

pgserver = pytest.importorskip("pgserver", reason="pgserver wheel unavailable on this platform")

REPO_ROOT = Path(__file__).resolve().parents[2]


@dataclass
class Database:
    owner_url: str
    app_url: str
    tenant_a: str
    tenant_b: str
    email_a: str
    email_b: str
    admin_password: str
    webhook_secret: str


def _dsn(user: str, password: str, socket_dir: Path) -> str:
    # Dummy TCP host satisfies DSN validation; asyncpg connects through
    # the Unix socket named by the host query parameter.
    return f"postgresql+asyncpg://{user}:{password}@localhost:5432/postgres?host={socket_dir}"


@pytest.fixture(scope="session")
def database(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Database]:
    socket_dir = tmp_path_factory.mktemp("pg")
    server = pgserver.get_server(str(socket_dir))
    app_password = secrets.token_urlsafe(24)
    admin_password = secrets.token_urlsafe(24)
    owner_url = _dsn("postgres", "", socket_dir).replace("postgres:@", "postgres@")
    app_url = _dsn("farolai_app", app_password, socket_dir)

    env = {
        **os.environ,
        "MIGRATION_DATABASE_URL": owner_url,
        "DATABASE_URL": app_url,
        "FAROLAI_APP_PASSWORD": app_password,
    }
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr

    os.environ["DATABASE_URL"] = app_url
    os.environ["MIGRATION_DATABASE_URL"] = owner_url
    os.environ["JWT_SECRET"] = secrets.token_urlsafe(48)
    webhook_secret = secrets.token_urlsafe(48)
    os.environ["WHATSAPP_WEBHOOK_SECRET"] = webhook_secret

    from app.core.config import get_settings
    from app.core.security import hash_password
    from app.db.session import get_engine, get_sessionmaker

    get_settings.cache_clear()
    get_engine.cache_clear()
    get_sessionmaker.cache_clear()

    tenants: dict[str, str] = {}
    emails = {"a": "admin@brokerage-a.example", "b": "admin@brokerage-b.example"}

    async def bootstrap() -> None:
        engine = create_async_engine(owner_url)
        try:
            async with engine.begin() as connection:
                for key in ("a", "b"):
                    row = (
                        await connection.execute(
                            text(
                                "SELECT * FROM farolai_bootstrap_tenant"
                                "(:name, :slug, :email, :password_hash)"
                            ),
                            {
                                "name": f"Brokerage {key.upper()}",
                                "slug": f"brokerage-{key}",
                                "email": emails[key],
                                "password_hash": hash_password(admin_password),
                            },
                        )
                    ).one()
                    tenants[key] = str(row.tenant_id)
        finally:
            await engine.dispose()

    import asyncio

    asyncio.run(bootstrap())

    yield Database(
        owner_url=owner_url,
        app_url=app_url,
        tenant_a=tenants["a"],
        tenant_b=tenants["b"],
        email_a=emails["a"],
        email_b=emails["b"],
        admin_password=admin_password,
        webhook_secret=webhook_secret,
    )

    asyncio.run(get_engine().dispose())
    get_settings.cache_clear()
    get_engine.cache_clear()
    get_sessionmaker.cache_clear()
    server.cleanup()


def reset_app_engine() -> None:
    """Drop the cached engine/sessionmaker between TestClient portals.

    Each TestClient context manager runs its own event loop; pooled
    asyncpg connections are bound to the loop that created them, so a
    second client must start from a fresh engine.
    """
    from app.db.session import get_engine, get_sessionmaker

    get_engine.cache_clear()
    get_sessionmaker.cache_clear()

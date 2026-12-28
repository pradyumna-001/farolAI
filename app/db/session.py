"""Async engine/session factory with per-transaction tenant context.

Tenant context is set with ``set_config('app.current_tenant_id', ..., true)``
— the parameterized equivalent of ``SET LOCAL`` (``SET`` cannot take bind
parameters). ``is_local=true`` scopes it to the current transaction, so a
pooled connection can never leak one brokerage's context into the next
request. Row-level security policies read this setting (ADR-001); without
it they match no rows.
"""

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import lru_cache

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import get_settings

TENANT_SETTING = "app.current_tenant_id"


@lru_cache
def get_engine() -> AsyncEngine:
    return create_async_engine(str(get_settings().database_url), pool_pre_ping=True)


@lru_cache
def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(get_engine(), expire_on_commit=False)


async def set_tenant_context(session: AsyncSession, tenant_id: uuid.UUID) -> None:
    await session.execute(
        text("SELECT set_config(:name, :value, true)"),
        {"name": TENANT_SETTING, "value": str(tenant_id)},
    )


@asynccontextmanager
async def tenant_session(tenant_id: uuid.UUID) -> AsyncIterator[AsyncSession]:
    """Session in a transaction scoped to one tenant; commits on success."""
    async with get_sessionmaker()() as session, session.begin():
        await set_tenant_context(session, tenant_id)
        yield session


@asynccontextmanager
async def plain_session() -> AsyncIterator[AsyncSession]:
    """Session without tenant context.

    Only for the login lookup, which goes through a SECURITY DEFINER
    function; tenant tables return no rows without a tenant setting.
    """
    async with get_sessionmaker()() as session, session.begin():
        yield session

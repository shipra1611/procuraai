"""Tenant-scoped database access.

Every request runs inside ONE transaction with app.current_org set via
set_config(..., is_local=true). The setting dies with the transaction, so a
pooled connection can never carry one tenant's context into another request.
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncIterator
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

_engine: AsyncEngine | None = None


def init_engine(url: str) -> AsyncEngine:
    global _engine
    _engine = create_async_engine(url, pool_size=10, max_overflow=10, pool_pre_ping=True)
    return _engine


async def dispose_engine() -> None:
    global _engine
    if _engine is not None:
        await _engine.dispose()
        _engine = None


@asynccontextmanager
async def tenant_tx(org_id: UUID | None) -> AsyncIterator[AsyncConnection]:
    """org_id=None runs with no tenant (RLS tables return nothing); used for login lookups."""
    assert _engine is not None, "engine not initialised"
    async with _engine.connect() as conn:
        async with conn.begin():
            if org_id is not None:
                await conn.execute(text("SELECT set_config('app.current_org', :o, true)"),
                                   {"o": str(org_id)})
            yield conn

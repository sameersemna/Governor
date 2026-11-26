"""Persistence. SQLAlchemy 2 async + asyncpg; schema managed by Alembic.

Reference schema: migrations/0001_init.sql (P1-T5 turns it into an Alembic revision).
Hot state (health, scores, session pins, decision cache) lives in Redis; see
docs/DATA_MODEL.md for the key layout.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)


def create_database_engine(database_url: str) -> AsyncEngine:
    return create_async_engine(database_url, pool_pre_ping=True)


@asynccontextmanager
async def session_scope(
    engine: AsyncEngine,
) -> AsyncIterator[AsyncSession]:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        try:
            yield session
        finally:
            await session.close()

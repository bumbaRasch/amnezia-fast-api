"""Database engine, session factory, and Base model."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Annotated

from fastapi import Depends
from sqlalchemy import MetaData
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.config import settings

# Consistent constraint naming convention (required for Alembic autogenerate
# to produce deterministic migration names and for batch-mode ALTER on PG).
_naming_convention = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

_db_url = settings.database_url

# Build engine kwargs depending on driver
_engine_kwargs: dict = {
    "echo": settings.log_level == "DEBUG",
}

if "sqlite" in _db_url:
    # SQLite: used in tests only
    _engine_kwargs["connect_args"] = {"check_same_thread": False}
else:
    # PostgreSQL (asyncpg): production pool settings
    _engine_kwargs["pool_size"] = settings.db_pool_size
    _engine_kwargs["max_overflow"] = settings.db_max_overflow
    _engine_kwargs["pool_pre_ping"] = True  # reconnect stale connections
    _engine_kwargs["connect_args"] = {"timeout": 10}  # asyncpg connect timeout
    _engine_kwargs["pool_timeout"] = 5  # max seconds to wait for a pool slot

engine = create_async_engine(_db_url, **_engine_kwargs)

async_session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=_naming_convention)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """Yield an async DB session with proper rollback on errors.

    On exception: explicit rollback before re-raising.
    On success: caller is responsible for commit() — no auto-commit.
    Context manager handles close() in all cases.
    """
    async with async_session() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise


# ── Annotated DI types (modern FastAPI pattern) ──────────────────

DB = Annotated[AsyncSession, Depends(get_db)]

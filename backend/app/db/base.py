"""SQLAlchemy 2 async engine + session factory.

All ORM models inherit from ``Base``. Request handlers get an async session
via the ``get_db_session`` FastAPI dependency::

    @router.get("/whatever")
    async def whatever(db: AsyncSession = Depends(get_db_session)):
        ...
"""
from __future__ import annotations

from typing import AsyncGenerator, Optional

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from ..config import get_settings


class Base(DeclarativeBase):
    """Shared declarative base for all ORM models."""


# --------------------------------------------------------------------------- #
# Engine / session factory (lazily built so importing this module is cheap and
# doesn't connect to the DB until something actually queries).
# --------------------------------------------------------------------------- #
_engine: Optional[AsyncEngine] = None
_session_factory: Optional[async_sessionmaker[AsyncSession]] = None


def _build_engine() -> AsyncEngine:
    settings = get_settings()
    url = settings.async_database_url
    if not url:
        raise RuntimeError(
            "DATABASE_URL is not configured. Add it to backend/.env."
        )
    return create_async_engine(
        url,
        echo=False,
        pool_pre_ping=True,
        # Supabase free tier can be slow to wake; keep a modest pool.
        pool_size=5,
        max_overflow=5,
    )


def engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        _engine = _build_engine()
    return _engine


def async_session_factory() -> async_sessionmaker[AsyncSession]:
    global _session_factory
    if _session_factory is None:
        _session_factory = async_sessionmaker(
            bind=engine(),
            expire_on_commit=False,
            class_=AsyncSession,
        )
    return _session_factory


async def get_db_session() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency that yields a per-request AsyncSession."""
    factory = async_session_factory()
    async with factory() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise

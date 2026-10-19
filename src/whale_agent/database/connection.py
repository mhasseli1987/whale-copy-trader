"""
Database connection and session management.
"""
from __future__ import annotations
from contextlib import asynccontextmanager
from typing import AsyncGenerator
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from whale_agent.config import get_config


class Base(DeclarativeBase):
    pass


_engine = None
_session_factory = None


def _normalize_db_url(db_url: str) -> str:
    """Ensure the URL has the correct async driver prefix."""
    if db_url.startswith("postgresql://"):
        return db_url.replace("postgresql://", "postgresql+asyncpg://", 1)
    if db_url.startswith("postgres://"):
        return db_url.replace("postgres://", "postgresql+asyncpg://", 1)
    return db_url


def get_engine():
    """Get or create the async engine."""
    global _engine
    if _engine is None:
        cfg = get_config()
        db_url = cfg.database.url
        if not db_url:
            # Default to SQLite for development
            db_url = "sqlite+aiosqlite:///./data/whale_agent.db"
        else:
            db_url = _normalize_db_url(db_url)
        _engine = create_async_engine(
            db_url,
            echo=cfg.database.echo,
            pool_size=cfg.database.pool_size,
            max_overflow=cfg.database.max_overflow,
            pool_timeout=cfg.database.pool_timeout,
        )
    return _engine


def reset_engine() -> None:
    """Reset the engine (e.g., after DATABASE_URL change)."""
    global _engine, _session_factory
    if _engine is not None:
        try:
            import asyncio
            loop = asyncio.get_event_loop()
            if loop.is_running():
                asyncio.ensure_future(_engine.dispose())
            else:
                loop.run_until_complete(_engine.dispose())
        except Exception:
            pass
    _engine = None
    _session_factory = None


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """Get or create the session factory."""
    global _session_factory
    if _session_factory is None:
        _session_factory = async_sessionmaker(
            get_engine(), class_=AsyncSession, expire_on_commit=False
        )
    return _session_factory


@asynccontextmanager
async def get_session() -> AsyncGenerator[AsyncSession, None]:
    """Get a database session with automatic commit/rollback."""
    factory = get_session_factory()
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def init_db() -> None:
    """Initialize database (create tables)."""
    engine = get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def close_db() -> None:
    """Close database connections."""
    global _engine, _session_factory
    if _engine:
        await _engine.dispose()
        _engine = None
        _session_factory = None
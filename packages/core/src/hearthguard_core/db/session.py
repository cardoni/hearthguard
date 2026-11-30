"""Async SQLAlchemy engine/session management + Postgres advisory lock helper."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import StaticPool

from hearthguard_core.db.models import Base

_ASYNCPG_STRIP_QUERY_KEYS = frozenset({"sslmode", "channel_binding"})


def normalize_async_database_url(url: str) -> str:
    """Convert standard `postgres://` or `postgresql://` Fly/Supabase URLs to `postgresql+asyncpg://`."""
    if url.startswith("postgres://"):
        return "postgresql+asyncpg://" + url[len("postgres://") :]
    if url.startswith("postgresql://") and "+asyncpg" not in url:
        return "postgresql+asyncpg://" + url[len("postgresql://") :]
    return url


def prepare_async_database_config(url: str) -> tuple[str, dict[str, Any]]:
    """Return `(async_sqlalchemy_url, connect_args)` safe for Fly Managed Postgres & PgBouncer.

    Translates libpq `sslmode=` into asyncpg's `ssl=` connect_arg, drops unsupported libpq
    query keys (`channel_binding`), and disables prepared statement caching (`statement_cache_size=0`)
    so PgBouncer transaction pooling never raises `DuplicatePreparedStatementError`.
    """
    normalized = normalize_async_database_url(url)
    if not normalized.startswith("postgresql+asyncpg://"):
        return normalized, {}

    parsed = urlsplit(normalized)
    connect_args: dict[str, Any] = {"statement_cache_size": 0}
    kept_params: list[tuple[str, str]] = []
    for key, value in parse_qsl(parsed.query, keep_blank_values=True):
        lower_key = key.lower()
        if lower_key == "sslmode" and value:
            connect_args["ssl"] = value
        elif lower_key in _ASYNCPG_STRIP_QUERY_KEYS:
            continue
        else:
            kept_params.append((key, value))

    clean_url = urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path, urlencode(kept_params), parsed.fragment)
    )
    return clean_url, connect_args


class DatabaseManager:
    """Manages async SQLAlchemy engine pools for main API/workers and isolated webhook ingest."""

    def __init__(
        self,
        database_url: str,
        *,
        pool_size: int = 5,
        max_overflow: int = 5,
        pool_timeout: float = 10.0,
    ) -> None:
        self.database_url, self.connect_args = prepare_async_database_config(database_url)
        self.is_postgres = self.database_url.startswith("postgresql")
        self.is_sqlite = self.database_url.startswith("sqlite")

        if self.is_sqlite:
            engine_kwargs: dict[str, object] = {}
            if ":memory:" in self.database_url:
                engine_kwargs["poolclass"] = StaticPool
            self.engine: AsyncEngine = create_async_engine(self.database_url, **engine_kwargs)
        else:
            self.engine = create_async_engine(
                self.database_url,
                pool_size=pool_size,
                max_overflow=max_overflow,
                pool_timeout=pool_timeout,
                pool_pre_ping=True,
                connect_args=self.connect_args,
            )

        self.session_factory: async_sessionmaker[AsyncSession] = async_sessionmaker(
            self.engine,
            expire_on_commit=False,
        )
        # Fallback in-process per-key locks when running unit/soak tests on SQLite
        self._sqlite_advisory_locks: dict[str, asyncio.Lock] = {}

    async def create_schema(self) -> None:
        """Create all tables (used in local dev & tests; prod uses Alembic migrations)."""
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def dispose(self) -> None:
        await self.engine.dispose()

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        async with self.session_factory() as sess:
            yield sess

    @asynccontextmanager
    async def advisory_xact_lock(
        self,
        session: AsyncSession,
        lock_key: str,
    ) -> AsyncIterator[None]:
        """Acquire a transaction-scoped Postgres advisory lock (or per-key async lock on SQLite).

        Used exclusively by RingTokenRefresher to guarantee zero concurrent OAuth refresh
        races across backend/scheduler replicas (ADR-004).
        """
        if self.is_postgres:
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:lock_key))"),
                {"lock_key": lock_key},
            )
            yield
        else:
            lock = self._sqlite_advisory_locks.setdefault(lock_key, asyncio.Lock())
            async with lock:
                yield

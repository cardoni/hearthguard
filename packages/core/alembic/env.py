"""Async Alembic environment targeting HearthGuard SQLAlchemy metadata."""

from __future__ import annotations

import asyncio
import os

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from hearthguard_core.db.models import Base
from hearthguard_core.db.session import prepare_async_database_config

config = context.config
target_metadata = Base.metadata


def _database_config() -> tuple[str, dict[str, object]]:
    env_url = os.environ.get("DATABASE_URL", "").strip()
    if env_url:
        return prepare_async_database_config(env_url)
    return prepare_async_database_config(config.get_main_option("sqlalchemy.url") or "")


def run_migrations_offline() -> None:
    url, _ = _database_config()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def _do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    url, connect_args = _database_config()
    section = config.get_section(config.config_ini_section, {})
    section["sqlalchemy.url"] = url
    connectable = async_engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        connect_args=connect_args,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(_do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()

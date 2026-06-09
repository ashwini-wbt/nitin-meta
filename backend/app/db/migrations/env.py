"""Alembic environment.

Reads DATABASE_URL from app.config (which loads backend/.env).
Uses the sync (psycopg2) driver for migrations since Alembic + asyncpg
needs extra ceremony and we don't gain anything from async at migration time.
"""
from __future__ import annotations

import os
import sys
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import engine_from_config, pool

# Make ``app.*`` importable regardless of where alembic is invoked from.
HERE = Path(__file__).resolve()
BACKEND_DIR = HERE.parents[3]  # backend/
sys.path.insert(0, str(BACKEND_DIR))

from app.config import get_settings  # noqa: E402
from app.db.base import Base  # noqa: E402
from app.db import models  # noqa: F401,E402  # ensure ORM models register

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Inject DB URL from app config (env / .env).
settings = get_settings()
db_url = settings.sync_database_url
if not db_url:
    raise RuntimeError(
        "DATABASE_URL is empty. Set it in backend/.env before running alembic."
    )
config.set_main_option("sqlalchemy.url", db_url)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=db_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()

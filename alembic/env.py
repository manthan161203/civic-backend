import asyncio
import os
import sys
from logging.config import fileConfig

from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import context

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.core.config import settings, validate_settings
from app.core.database import Base, build_async_database_url

# Importing the package registers every model with Base.metadata, which is what
# autogenerate diffs against. Import the package rather than naming individual
# models: an explicit list silently goes stale when a model is added, and a
# model missing from Base.metadata makes autogenerate emit a DROP TABLE for it.
import app.models  # noqa: F401

# Fail here rather than in the API container. runtime=False skips the checks a
# migration cannot satisfy and does not need — it never sends an SMS or serves a
# photo — while still enforcing secret strength and a valid database URL.
validate_settings(runtime=False)

config = context.config
# Migrations use the app's own driver (asyncpg); there is no sync driver installed.
database_url = build_async_database_url(settings.DATABASE_URL)
config.set_main_option("sqlalchemy.url", database_url)

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """Write the migration SQL without a database connection (``alembic upgrade --sql``)."""
    context.configure(
        url=database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def _run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    """Run the migrations on one asyncpg connection; the migration code itself is sync."""
    engine = create_async_engine(database_url, poolclass=pool.NullPool)
    async with engine.connect() as connection:
        await connection.run_sync(_run_migrations)
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())

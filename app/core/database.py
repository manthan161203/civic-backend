"""The database layer: the one engine (asyncpg), the session factory, the declarative base,
the request dependency, and the pool statistics the health checks read.

Rules (CLAUDE.md): one ``AsyncSession`` per request, ``expire_on_commit=False`` so objects
stay readable after a commit, relationships loaded with ``selectinload``, and services (not
repositories) commit. Code written against a sync ``Session`` (the outbox, notifications,
rewards and the jobs) runs through ``AsyncSession.run_sync`` on this same engine; there is no
second, sync engine.
"""

import asyncio
import threading
from collections.abc import AsyncIterator, Callable
from typing import Any, TypeVar
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import event, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import declarative_base

from app.core.config import settings
from app.core.exceptions import ConflictError
from app.core.logger import get_logger

logger = get_logger("database")

ResultT = TypeVar("ResultT")

Base = declarative_base()

UNIQUE_VIOLATION_SQLSTATE = "23505"
LOCK_NOT_AVAILABLE_SQLSTATE = "55P03"


def is_lock_timeout(error: Exception) -> bool:
    """Whether a database error is Postgres giving up on a row lock (``lock_timeout``)."""
    return getattr(getattr(error, "orig", None), "sqlstate", None) == LOCK_NOT_AVAILABLE_SQLSTATE


def build_async_database_url(database_url: str) -> str:
    """The same database, addressed through the asyncpg driver.

    ``DATABASE_URL`` is written in the libpq form (``postgresql://``). asyncpg names its TLS switch ``ssl``
    rather than ``sslmode`` and rejects libpq-only options, so those are mapped
    or dropped here instead of asking for a second URL in every environment.
    """
    parts = urlsplit(database_url)
    scheme = "postgresql+asyncpg"
    query = []
    for key, value in parse_qsl(parts.query):
        if key == "sslmode":
            query.append(("ssl", value))
        elif key in ("connect_timeout", "application_name", "keepalives", "keepalives_idle"):
            continue
        else:
            query.append((key, value))
    return urlunsplit((scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def build_timeout_settings() -> dict[str, str]:
    """Postgres session settings every app connection gets, in milliseconds."""
    return {
        "statement_timeout": str(settings.DB_STATEMENT_TIMEOUT_MS),
        "lock_timeout": str(settings.DB_LOCK_TIMEOUT_MS),
        "idle_in_transaction_session_timeout": str(settings.DB_IDLE_IN_TRANSACTION_TIMEOUT_MS),
    }


async_engine = create_async_engine(
    build_async_database_url(settings.DATABASE_URL),
    pool_size=settings.DB_POOL_SIZE,
    max_overflow=settings.DB_MAX_OVERFLOW,
    pool_pre_ping=True,
    pool_recycle=300,
    pool_timeout=15,
    connect_args={
        "server_settings": {"application_name": "civic_app_async", **build_timeout_settings()},
        "timeout": settings.DB_CONNECT_TIMEOUT_SECONDS,
    },
)

AsyncSessionLocal = async_sessionmaker(async_engine, expire_on_commit=False, autoflush=False)

STARTUP_CHECK_ATTEMPTS = 3
STARTUP_CHECK_DELAY_SECONDS = 2


class PoolCounters:
    """Connections the pool has opened, checked out and taken back, for the health checks."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.total_connections_created = 0
        self.total_checkins = 0
        self.total_checkouts = 0

    def count(self, field: str) -> None:
        with self.lock:
            setattr(self, field, getattr(self, field) + 1)


pool_counters = PoolCounters()
_sync_engine = async_engine.sync_engine
event.listen(_sync_engine, "connect", lambda *_: pool_counters.count("total_connections_created"))
event.listen(_sync_engine, "checkin", lambda *_: pool_counters.count("total_checkins"))
event.listen(_sync_engine, "checkout", lambda *_: pool_counters.count("total_checkouts"))


def get_pool_stats() -> dict:
    """Pool size, connections in use and overflow, plus the running counters."""
    pool: Any = _sync_engine.pool
    return {
        "pool_size": pool.size() if hasattr(pool, "size") else "N/A",
        "checked_out": pool.checkedout() if hasattr(pool, "checkedout") else "N/A",
        "overflow": pool.overflow() if hasattr(pool, "overflow") else "N/A",
        "total_connections_created": pool_counters.total_connections_created,
        "total_checkins": pool_counters.total_checkins,
        "total_checkouts": pool_counters.total_checkouts,
    }


async def check_database_connection() -> bool:
    """Whether the database answers, tried a few times at startup; logged either way."""
    for attempt in range(1, STARTUP_CHECK_ATTEMPTS + 1):
        try:
            async with async_engine.connect() as connection:
                await connection.execute(text("SELECT 1"))
            logger.info("Database connection verified; pool stats: %s", get_pool_stats())
            return True
        except Exception as error:
            logger.warning(
                "Database connection attempt %s/%s failed: %s",
                attempt,
                STARTUP_CHECK_ATTEMPTS,
                error,
            )
            if attempt < STARTUP_CHECK_ATTEMPTS:
                await asyncio.sleep(STARTUP_CHECK_DELAY_SECONDS)
    logger.error("Database connection failed after %s attempts", STARTUP_CHECK_ATTEMPTS)
    return False


async def run_in_sync_session(work: Callable[..., ResultT], *args: Any) -> ResultT:
    """Run ``work(session, *args)``, written for a sync ``Session``, in a new session.

    The session is ``AsyncSession.run_sync``'s, on the one async engine: ``work`` may query,
    commit and lazy-load as before, and it never blocks another request's connection.
    """
    async with AsyncSessionLocal() as session:
        try:
            return await session.run_sync(work, *args)
        except Exception:
            await session.rollback()
            raise


async def end_read_transaction(session: AsyncSession) -> None:
    """End the request's open read transaction before it waits on a slow outside call.

    Postgres ends a session left idle inside a transaction after
    ``DB_IDLE_IN_TRANSACTION_TIMEOUT_MS``, and one Gemini call with its retries can take
    longer. The request then failed while its session closed, after the response had
    started (Sentry: "response already started"), and the connection sat unused meanwhile.
    Only reads have happened, so the commit writes nothing; it returns the connection to
    the pool, and ``expire_on_commit=False`` keeps every loaded object readable.
    """
    if session.in_transaction():
        await session.commit()


async def get_async_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency: one AsyncSession per request, rolled back on error."""
    async with AsyncSessionLocal() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise


async def flush_or_conflict(session: AsyncSession, conflict_message: str) -> None:
    """Flush pending writes, turning a unique-index violation into ``ConflictError`` (409).

    An "is it taken?" check before a write cannot stop a parallel request from taking
    the same phone or email between the check and the write. The unique index does,
    and this makes that outcome a conflict the client can show instead of a 500.
    """
    try:
        await session.flush()
    except IntegrityError as error:
        await session.rollback()
        if getattr(error.orig, "sqlstate", None) == UNIQUE_VIOLATION_SQLSTATE:
            raise ConflictError(conflict_message) from error
        raise

"""The async database layer: engine, session factory and the request dependency.

New code (``app/repositories``, ``app/services``, ``/api/v1`` routes) uses this.
The sync engine in ``app/database.py`` keeps serving the legacy routes until each
domain moves over (roadmap P4); both read the same ``DATABASE_URL``.

Rules (CLAUDE.md, target architecture): one ``AsyncSession`` per request,
``expire_on_commit=False`` so objects stay readable after a commit, relationships
loaded with ``selectinload``, and services (not repositories) commit.
"""

from collections.abc import AsyncIterator
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.core.exceptions import ConflictError

UNIQUE_VIOLATION_SQLSTATE = "23505"
LOCK_NOT_AVAILABLE_SQLSTATE = "55P03"


def is_lock_timeout(error: Exception) -> bool:
    """Whether a database error is Postgres giving up on a row lock (``lock_timeout``)."""
    return getattr(getattr(error, "orig", None), "sqlstate", None) == LOCK_NOT_AVAILABLE_SQLSTATE


def build_sync_database_url(database_url: str) -> str:
    """The same database, addressed through psycopg2 for the legacy sync engine.

    SQLAlchemy 2.1 made psycopg (version 3) the default driver for a bare ``postgresql://``
    URL. The sync engine and Alembic run on psycopg2 until P6 removes them, so a URL that
    names no driver is pointed at it here.
    """
    parts = urlsplit(database_url)
    if parts.scheme in ("postgresql", "postgres"):
        return urlunsplit(parts._replace(scheme="postgresql+psycopg2"))
    return database_url


def build_async_database_url(database_url: str) -> str:
    """The same database, addressed through the asyncpg driver.

    ``DATABASE_URL`` is written for psycopg2. asyncpg names its TLS switch ``ssl``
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

"""Sessions that really commit, for tests that race two requests against each other.

``async_session`` runs a whole test inside one rolled-back transaction on one
connection, so two "requests" made through it can never overlap. A race test
needs separate connections whose commits the other one sees. These sessions give
that; the test must delete what it wrote, because nothing rolls it back.

Use them in a test module with
``pytest_plugins = ["tests.support.async_db", "tests.support.concurrency"]``.
"""

from collections.abc import AsyncIterator

import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.database import build_async_database_url
from tests.conftest import TEST_DATABASE_URL


@pytest_asyncio.fixture
async def committing_session_factory(engine) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """A factory of independent sessions, one connection each. Depends on ``engine`` for the schema."""
    test_engine = create_async_engine(
        build_async_database_url(TEST_DATABASE_URL), poolclass=NullPool
    )
    try:
        yield async_sessionmaker(test_engine, expire_on_commit=False)
    finally:
        await test_engine.dispose()

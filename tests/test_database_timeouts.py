"""Every connection the app opens carries statement, lock and idle-transaction timeouts.

Before this, none were set: one slow query or a forgotten open transaction could hold a
pool connection and its row locks for as long as it liked, and a stuck request starved
every other request in the process. A timeout now ends it, and the client gets a 503
(or a 409 for a lock it could not get) instead of a 500.
"""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.core.config import settings
from app.core.database import async_engine
from app.database import engine as sync_engine
from tests.conftest import auth_header
from tests.support.async_db import make_async_user

pytest_plugins = ["tests.support.async_db"]

TIMEOUT_SETTINGS_QUERY = text(
    "SELECT name, setting FROM pg_settings WHERE name IN "
    "('statement_timeout', 'lock_timeout', 'idle_in_transaction_session_timeout')"
)


def _expected_timeouts() -> dict[str, int]:
    return {
        "statement_timeout": settings.DB_STATEMENT_TIMEOUT_MS,
        "lock_timeout": settings.DB_LOCK_TIMEOUT_MS,
        "idle_in_transaction_session_timeout": settings.DB_IDLE_IN_TRANSACTION_TIMEOUT_MS,
    }


@pytest.mark.asyncio
async def test_async_engine_connections_carry_the_timeouts():
    try:
        async with async_engine.connect() as connection:
            rows = (await connection.execute(TIMEOUT_SETTINGS_QUERY)).all()
    finally:
        # The engine is module-wide; do not leave a connection bound to this test's loop.
        await async_engine.dispose()

    assert {name: int(value) for name, value in rows} == _expected_timeouts()


def test_sync_engine_connections_carry_the_timeouts():
    with sync_engine.connect() as connection:
        rows = connection.execute(TIMEOUT_SETTINGS_QUERY).all()

    assert {name: int(value) for name, value in rows} == _expected_timeouts()


class _PostgresError(Exception):
    def __init__(self, sqlstate: str):
        super().__init__(sqlstate)
        self.sqlstate = sqlstate


@pytest.mark.asyncio
@pytest.mark.parametrize(("sqlstate", "expected_status"), [("57014", 503), ("55P03", 409)])
async def test_database_timeouts_answer_with_a_retryable_status(
    async_client, async_session, monkeypatch, sqlstate, expected_status
):
    citizen = await make_async_user(async_session)

    async def timed_out(*args, **kwargs):
        raise DBAPIError("SELECT ...", None, _PostgresError(sqlstate))

    monkeypatch.setattr("app.services.issue_query_service.list_issues", timed_out)

    response = await async_client.get("/api/v1/issues", headers=auth_header(citizen))

    assert response.status_code == expected_status, response.text

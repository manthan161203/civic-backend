"""A retried /api/v1 write with the same Idempotency-Key is answered once, not done twice.

The clients retry a write after a timeout only when it carries an `Idempotency-Key`, but
the backend ignored the header: a report retried after a slow network was filed twice.
"""

import uuid

import pytest
import pytest_asyncio
from sqlalchemy import func, select, text

from app.core.database import AsyncSessionLocal, async_engine
from app.models.issue_model import Issue
from tests.conftest import auth_header
from tests.support.async_db import make_async_user

pytest_plugins = ["tests.support.async_db"]

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("covered_ward")]

NEW_ISSUE = {
    "issue_type": "pothole",
    "description": "deep pothole after the rain",
    "latitude": 23.06,
    "longitude": 72.6,
}


@pytest_asyncio.fixture(autouse=True)
async def dispose_app_engine():
    """The middleware uses the app's own engine; drop its connections with this test's loop."""
    yield
    await async_engine.dispose()


def _key() -> str:
    return str(uuid.uuid4())


async def _issue_count(async_session, reporter) -> int:
    return await async_session.scalar(
        select(func.count()).select_from(Issue).where(Issue.reporter_id == reporter.id)
    )


async def test_retried_report_with_the_same_key_files_one_issue(async_client, async_session):
    citizen = await make_async_user(async_session)
    headers = {**auth_header(citizen), "Idempotency-Key": _key()}

    first = await async_client.post("/api/v1/issues", headers=headers, json=NEW_ISSUE)
    retried = await async_client.post("/api/v1/issues", headers=headers, json=NEW_ISSUE)

    assert first.status_code == 201, first.text
    assert retried.status_code == 201
    assert retried.json()["data"]["id"] == first.json()["data"]["id"]
    assert retried.headers.get("idempotent-replayed") == "true"
    assert await _issue_count(async_session, citizen) == 1


async def test_same_key_with_a_different_request_is_refused(async_client, async_session):
    citizen = await make_async_user(async_session)
    headers = {**auth_header(citizen), "Idempotency-Key": _key()}

    await async_client.post("/api/v1/issues", headers=headers, json=NEW_ISSUE)
    changed = await async_client.post(
        "/api/v1/issues", headers=headers, json={**NEW_ISSUE, "description": "a different one"}
    )

    assert changed.status_code == 422, changed.text


async def test_key_still_in_progress_answers_409(async_client, async_session):
    citizen = await make_async_user(async_session)
    key = _key()
    async with AsyncSessionLocal() as other_request:
        await other_request.execute(
            text(
                "INSERT INTO idempotency_keys (user_id, key, method, path, request_sha256) "
                "VALUES (:user_id, :key, 'POST', '/api/v1/issues', 'in-progress')"
            ),
            {"user_id": citizen.id, "key": key},
        )
        await other_request.commit()

    response = await async_client.post(
        "/api/v1/issues",
        headers={**auth_header(citizen), "Idempotency-Key": key},
        json=NEW_ISSUE,
    )

    assert response.status_code == 409, response.text


async def test_keys_of_different_users_do_not_collide(async_client, async_session):
    first_citizen = await make_async_user(async_session)
    second_citizen = await make_async_user(async_session)
    key = _key()

    for citizen in (first_citizen, second_citizen):
        response = await async_client.post(
            "/api/v1/issues",
            headers={**auth_header(citizen), "Idempotency-Key": key},
            json=NEW_ISSUE,
        )
        assert response.status_code == 201, response.text

    assert await _issue_count(async_session, first_citizen) == 1
    assert await _issue_count(async_session, second_citizen) == 1


async def test_a_server_error_releases_the_key_for_a_retry(
    async_client, async_session, monkeypatch
):
    citizen = await make_async_user(async_session)
    headers = {**auth_header(citizen), "Idempotency-Key": _key()}
    from app.services import issue_command_service

    report_issue = issue_command_service.report_issue
    calls = 0

    async def fail_once(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("database went away")
        return await report_issue(*args, **kwargs)

    monkeypatch.setattr(issue_command_service, "report_issue", fail_once)

    with pytest.raises(RuntimeError):
        await async_client.post("/api/v1/issues", headers=headers, json=NEW_ISSUE)
    retried = await async_client.post("/api/v1/issues", headers=headers, json=NEW_ISSUE)

    assert retried.status_code == 201, retried.text
    assert await _issue_count(async_session, citizen) == 1


async def test_write_without_a_key_is_not_affected(async_client, async_session):
    citizen = await make_async_user(async_session)

    for _ in range(2):
        response = await async_client.post(
            "/api/v1/issues", headers=auth_header(citizen), json=NEW_ISSUE
        )
        assert response.status_code == 201

    assert await _issue_count(async_session, citizen) == 2

"""GET /api/v1/ai/issues/{issue_id}/translation: an issue's words for the staff who act on it."""

import json

import pytest

from app.constants.enums import UserRole
from app.core.config import settings
from app.integrations.ai import gemini_client
from app.models.issue_comment_model import IssueComment
from app.models.issue_model import Issue
from app.schemas.ai_schemas import TranslatedText, TranslationBatch
from tests.conftest import auth_header
from tests.support.async_db import make_async_issue, make_async_user
from tests.support.fake_gemini import structured_answer

pytest_plugins = ["tests.support.async_db", "tests.support.fake_gemini"]

pytestmark = pytest.mark.asyncio

GUJARATI = "ગટર ભરાઈ ગઈ છે, ફોન 9876543210"


def _translated(**call):
    """The fake model: every text it is sent comes back prefixed with EN:."""
    items = json.loads(call["contents"][-1])
    return structured_answer(
        TranslationBatch(
            items=[TranslatedText(key=item["key"], text=f"EN: {item['text']}") for item in items]
        )
    )


async def _issue_with_comments(async_session, worker):
    reporter = await make_async_user(async_session)
    issue = await make_async_issue(
        async_session, reporter, description=GUJARATI, assigned_worker_id=worker.id
    )
    public = IssueComment(issue_id=issue.id, author_id=reporter.id, body="ક્યારે ઠીક થશે?")
    internal = IssueComment(
        issue_id=issue.id, author_id=worker.id, body="Need a pump", is_internal=True
    )
    async_session.add_all([public, internal])
    await async_session.flush()
    return issue, public, internal


def _path(issue):
    return f"/api/v1/ai/issues/{issue.id}/translation"


async def test_a_worker_reads_the_issue_and_its_comments_translated(
    async_client, async_session, fake_gemini
):
    fake_gemini.side_effect = _translated
    worker = await make_async_user(async_session, UserRole.WORKER, language="en")
    issue, public, internal = await _issue_with_comments(async_session, worker)

    response = await async_client.get(_path(issue), headers=auth_header(worker))

    assert response.status_code == 200, response.text
    translation = response.json()["data"]
    assert translation["language"] == "en"
    assert translation["description"].startswith("EN: ગટર")
    assert "9876543210" not in translation["description"]
    assert {item["comment_id"] for item in translation["comments"]} == {
        str(public.id),
        str(internal.id),
    }
    stored = await async_session.get(Issue, issue.id, populate_existing=True)
    assert stored.description == GUJARATI, "the original is unchanged"


async def test_citizens_cannot_ask_for_translations(async_client, async_session, fake_gemini):
    citizen = await make_async_user(async_session)
    issue = await make_async_issue(async_session, citizen)

    response = await async_client.get(_path(issue), headers=auth_header(citizen))

    assert response.status_code == 403
    fake_gemini.assert_not_awaited()


async def test_a_worker_cannot_translate_someone_elses_issue(
    async_client, async_session, fake_gemini
):
    worker = await make_async_user(async_session, UserRole.WORKER)
    other = await make_async_user(async_session, UserRole.WORKER)
    issue, _, _ = await _issue_with_comments(async_session, other)

    response = await async_client.get(_path(issue), headers=auth_header(worker))

    assert response.status_code == 403
    fake_gemini.assert_not_awaited()


@pytest.mark.parametrize("setup", ["switched off", "no key", "model failed"])
async def test_translation_says_unavailable_instead_of_failing(
    async_client, async_session, fake_gemini, monkeypatch, setup
):
    if setup == "switched off":
        monkeypatch.setattr(settings, "AI_TRANSLATION_ENABLED", False)
    elif setup == "no key":
        monkeypatch.setattr(settings, "GEMINI_API_KEY", "")
        monkeypatch.setattr(gemini_client, "get_client", lambda: None)
    else:
        fake_gemini.side_effect = RuntimeError("boom")
    admin = await make_async_user(async_session, UserRole.ADMIN)
    worker = await make_async_user(async_session, UserRole.WORKER)
    issue, _, _ = await _issue_with_comments(async_session, worker)

    response = await async_client.get(
        _path(issue), headers=auth_header(admin), params={"language": "hi"}
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"]["is_available"] is False
    assert response.json()["data"]["description"] is None


async def test_an_unknown_language_is_a_422(async_client, async_session):
    admin = await make_async_user(async_session, UserRole.ADMIN)
    issue = await make_async_issue(async_session, admin)

    response = await async_client.get(
        _path(issue), headers=auth_header(admin), params={"language": "fr"}
    )

    assert response.status_code == 422


async def test_a_failed_answer_is_not_cached(monkeypatch):
    """A None from compute must not be stored, or one outage would stick for a week."""
    from app.integrations.cache import redis_client

    stored = {}

    class FakeRedis:
        async def get(self, key):
            return stored.get(key)

        async def set(self, key, value, ex):
            stored[key] = value

    monkeypatch.setattr(redis_client, "_get_async_client", lambda: FakeRedis())

    async def failed():
        return None

    assert await redis_client.get_or_compute("x", 60, failed) is None
    assert stored == {}

"""Duplicates by meaning: a report describing the same problem nearby, whatever its type.

A new report is embedded and compared with the embedded originals within 50 m and 48 h; a
close enough match marks it a duplicate exactly as the same-type rule does, so it is neither
auto-assigned nor announced. Off, without a key or on failure the report stands as filed.
"""

from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.time import now_utc
from app.integrations.ai import gemini_client
from app.models.issue_model import Issue
from app.services import issue_command_service
from app.utils.vector_math import cosine_similarity
from tests.conftest import auth_header
from tests.support.async_db import make_async_issue, make_async_user
from tests.support.fake_gemini import embedding_answer

pytest_plugins = ["tests.support.async_db", "tests.support.fake_gemini"]

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("covered_ward")]

LAT, LNG = 23.0225, 72.5714
BURST_PIPE = [1.0, 0.0, 0.2]
ALSO_BURST_PIPE = [0.98, 0.05, 0.21]
STREETLIGHT = [0.0, 1.0, 0.0]


@pytest.fixture
def side_effects(monkeypatch):
    assign = AsyncMock()
    monkeypatch.setattr(issue_command_service, "_auto_assign_new_issue", assign)
    monkeypatch.setattr(issue_command_service, "_tell_ward_subscribers", AsyncMock())
    return assign


async def _original(async_session, embedding, **fields):
    reporter = await make_async_user(async_session)
    defaults = dict(
        issue_type="drain",
        latitude=LAT,
        longitude=LNG,
        description="Water gushing from a broken pipe",
        description_embedding=embedding,
    )
    defaults.update(fields)
    return await make_async_issue(async_session, reporter, **defaults)


async def _report(async_client, async_session, **fields):
    citizen = await make_async_user(async_session)
    body = dict(
        issue_type="water",
        latitude=LAT + 0.0001,
        longitude=LNG,
        description="Pipe burst, water flooding the lane",
    )
    body.update(fields)
    response = await async_client.post("/api/v1/issues", headers=auth_header(citizen), json=body)
    assert response.status_code in (200, 201), response.text
    issue_id = response.json()["data"]["id"]
    return await async_session.get(Issue, issue_id, populate_existing=True)


async def _embedding(async_session, issue_id):
    """The stored embedding; the column is deferred, so it is selected on its own."""
    return await async_session.scalar(
        select(Issue.description_embedding).where(Issue.id == issue_id)
    )


async def test_a_report_meaning_the_same_nearby_is_a_duplicate_of_another_type(
    async_client, async_session, fake_gemini, side_effects
):
    original = await _original(async_session, BURST_PIPE)
    fake_gemini.embed_content.side_effect = [embedding_answer(ALSO_BURST_PIPE)]

    report = await _report(async_client, async_session)

    assert (report.is_duplicate, report.parent_issue_id) == (True, original.id)
    assert await _embedding(async_session, report.id) == pytest.approx(ALSO_BURST_PIPE)
    side_effects.assert_not_awaited()
    assert fake_gemini.embed_content.call_args.kwargs["model"] == settings.GEMINI_EMBEDDING_MODEL


async def test_a_report_meaning_the_same_stands_alone_when_the_citizen_confirmed_it_differs(
    async_client, async_session, fake_gemini, side_effects
):
    """B41: the citizen chose "It is a different problem", and the report was still linked."""
    await _original(async_session, BURST_PIPE)
    fake_gemini.embed_content.side_effect = [embedding_answer(ALSO_BURST_PIPE)]

    report = await _report(async_client, async_session, confirmed_not_duplicate=True)

    assert (report.is_duplicate, report.parent_issue_id) == (False, None)
    assert await _embedding(async_session, report.id) is not None, "kept for later reports"
    side_effects.assert_awaited_once()


@pytest.mark.parametrize(
    "original_fields",
    [
        {"description_embedding": STREETLIGHT},
        {"latitude": LAT + 0.01},
        {"created_at": now_utc() - timedelta(hours=49)},
        {"is_duplicate": True},
    ],
)
async def test_a_report_stands_when_nothing_nearby_means_the_same(
    async_client, async_session, fake_gemini, side_effects, original_fields
):
    await _original(async_session, BURST_PIPE, **original_fields)
    fake_gemini.embed_content.side_effect = [embedding_answer(ALSO_BURST_PIPE)]

    report = await _report(async_client, async_session)

    assert report.is_duplicate is False
    assert await _embedding(async_session, report.id) is not None, "kept for later reports"
    side_effects.assert_awaited_once()


@pytest.mark.parametrize("setup", ["switched off", "no key", "model failed"])
async def test_a_report_stands_when_meaning_cannot_be_compared(
    async_client, async_session, fake_gemini, side_effects, monkeypatch, setup
):
    await _original(async_session, BURST_PIPE)
    if setup == "switched off":
        monkeypatch.setattr(settings, "AI_SEMANTIC_DUPLICATES_ENABLED", False)
    elif setup == "no key":
        monkeypatch.setattr(settings, "GEMINI_API_KEY", "")
        monkeypatch.setattr(gemini_client, "get_client", lambda: None)
    else:
        fake_gemini.embed_content.side_effect = RuntimeError("boom")

    report = await _report(async_client, async_session)

    assert report.is_duplicate is False
    assert await _embedding(async_session, report.id) is None
    if setup != "model failed":
        fake_gemini.embed_content.assert_not_awaited()


async def test_numbers_are_taken_out_before_embedding(
    async_client, async_session, fake_gemini, side_effects
):
    fake_gemini.embed_content.side_effect = [embedding_answer(STREETLIGHT)]

    await _report(async_client, async_session, description="Light out, call 9876543210")

    assert "9876543210" not in fake_gemini.embed_content.call_args.kwargs["contents"]


async def test_cosine_similarity():
    assert cosine_similarity([1.0, 0.0], [2.0, 0.0]) == pytest.approx(1.0)
    assert cosine_similarity([1.0, 0.0], [0.0, 3.0]) == pytest.approx(0.0)
    assert cosine_similarity([1.0], [1.0, 2.0]) == 0.0
    assert cosine_similarity([0.0, 0.0], [1.0, 1.0]) == 0.0


async def test_an_embedding_is_charged_an_estimated_token_count(fake_gemini):
    from app.constants.ai import AiFeature
    from app.services import ai_usage_service

    fake_gemini.embed_content.side_effect = [embedding_answer(STREETLIGHT)]

    values = await gemini_client.embed(AiFeature.EMBED_ISSUE, "gemini-embedding-2", "x" * 400)

    assert values == pytest.approx(STREETLIGHT)
    assert ai_usage_service.record_usage.await_args.kwargs["input_tokens"] == 100

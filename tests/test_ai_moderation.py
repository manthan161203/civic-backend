"""AI moderation: the jobs process reads new comments and descriptions and queues the bad ones.

Nothing is hidden or deleted: a flag with source "ai" and no reporter goes to the admins'
moderation queue. Each text is read once; one the model could not read is left for the
next pass; with moderation off or no key nothing is read.
"""

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.constants.enums import UserRole
from app.core.config import settings
from app.models.issue_comment_model import IssueComment
from app.models.issue_flag_model import IssueFlag
from app.models.issue_model import Issue
from app.repositories.moderation_repository import ModerationRepository
from app.schemas.ai_schemas import ModerationVerdict
from app.services.moderation_service import run_moderation_pass
from tests.conftest import auth_header
from tests.support.async_db import make_async_issue, make_async_user
from tests.support.fake_gemini import structured_answer

pytest_plugins = ["tests.support.async_db", "tests.support.fake_gemini"]

pytestmark = pytest.mark.asyncio

ABUSIVE = "You idiot councillor, I know where you live"
FINE = "The pothole near the school is still there after a week"
CLEAN = ModerationVerdict(is_acceptable=True, category="none")
THREAT = ModerationVerdict(is_acceptable=False, category="threat", reason="Threatens an official")


def _judge(**call):
    """The fake model: anything containing ABUSIVE is a threat, everything else is fine."""
    text = call["contents"][-1]
    return structured_answer(THREAT if "idiot" in text else CLEAN)


async def _comment(async_session, issue, author, body, **fields):
    comment = IssueComment(issue_id=issue.id, author_id=author.id, body=body, **fields)
    async_session.add(comment)
    await async_session.flush()
    return comment


async def _flags(async_session):
    rows = await async_session.scalars(select(IssueFlag).order_by(IssueFlag.created_at))
    return rows.all()


async def test_an_abusive_comment_and_description_go_to_the_queue_and_stay(
    async_client, async_session, fake_gemini
):
    fake_gemini.side_effect = _judge
    citizen = await make_async_user(async_session)
    issue = await make_async_issue(async_session, citizen, description=ABUSIVE)
    comment = await _comment(async_session, issue, citizen, ABUSIVE)
    await _comment(async_session, issue, citizen, FINE)

    flagged = await run_moderation_pass(async_session)

    assert flagged == 2
    flags = await _flags(async_session)
    assert {(flag.issue_id, flag.comment_id) for flag in flags} == {
        (issue.id, None),
        (issue.id, comment.id),
    }
    assert all(flag.source == "ai" and flag.reporter_id is None for flag in flags)
    assert all(flag.status == "pending" and "threat" in flag.details for flag in flags)
    stored = await async_session.get(IssueComment, comment.id, populate_existing=True)
    assert stored.body == ABUSIVE, "nothing is hidden or deleted"

    admin = await make_async_user(async_session, UserRole.ADMIN)
    listed = await async_client.get("/api/v1/admin/flags", headers=auth_header(admin))
    assert {item["source"] for item in listed.json()["data"]["items"]} == {"ai"}
    assert all(item["reporter_id"] is None for item in listed.json()["data"]["items"])


async def test_each_text_is_read_once(async_session, fake_gemini):
    fake_gemini.side_effect = _judge
    citizen = await make_async_user(async_session)
    issue = await make_async_issue(async_session, citizen, description=FINE)
    await _comment(async_session, issue, citizen, FINE)

    await run_moderation_pass(async_session)
    calls = fake_gemini.await_count
    await run_moderation_pass(async_session)

    assert calls == 2
    assert fake_gemini.await_count == calls
    assert await _flags(async_session) == []
    stored = await async_session.get(Issue, issue.id, populate_existing=True)
    assert stored.moderated_at is not None


async def test_internal_notes_are_marked_read_without_the_model(async_session, fake_gemini):
    fake_gemini.side_effect = _judge
    citizen = await make_async_user(async_session)
    issue = await make_async_issue(async_session, citizen, description="")
    note = await _comment(async_session, issue, citizen, ABUSIVE, is_internal=True)

    flagged = await run_moderation_pass(async_session)

    assert flagged == 0
    fake_gemini.assert_not_awaited()
    stored = await async_session.get(IssueComment, note.id, populate_existing=True)
    assert stored.moderated_at is not None


async def test_text_the_model_could_not_read_is_left_for_the_next_pass(async_session, fake_gemini):
    fake_gemini.side_effect = RuntimeError("boom")
    citizen = await make_async_user(async_session)
    issue = await make_async_issue(async_session, citizen, description=FINE)

    await run_moderation_pass(async_session)

    stored = await async_session.get(Issue, issue.id, populate_existing=True)
    assert stored.moderated_at is None
    assert await _flags(async_session) == []


@pytest.mark.parametrize("setup", ["switched off", "no key"])
async def test_nothing_is_read_when_moderation_is_unavailable(
    async_session, fake_gemini, monkeypatch, setup
):
    if setup == "switched off":
        monkeypatch.setattr(settings, "AI_MODERATION_ENABLED", False)
    else:
        monkeypatch.setattr(settings, "GEMINI_API_KEY", "")
    citizen = await make_async_user(async_session)
    issue = await make_async_issue(async_session, citizen, description=ABUSIVE)

    assert await run_moderation_pass(async_session) == 0

    fake_gemini.assert_not_awaited()
    stored = await async_session.get(Issue, issue.id, populate_existing=True)
    assert stored.moderated_at is None


async def test_numbers_are_taken_out_before_the_model_reads_the_text(async_session, fake_gemini):
    fake_gemini.side_effect = _judge
    citizen = await make_async_user(async_session)
    await make_async_issue(async_session, citizen, description="Call me on 9876543210 please")

    await run_moderation_pass(async_session)

    sent = fake_gemini.call_args.kwargs["contents"][-1]
    assert "9876543210" not in sent


async def test_ai_flags_an_issue_once(async_session):
    citizen = await make_async_user(async_session)
    issue = await make_async_issue(async_session, citizen)
    repository = ModerationRepository(async_session)

    for _ in range(2):
        await repository.add_ai_flag(
            issue_id=issue.id, comment_id=None, reason="inappropriate", details="AI moderation"
        )

    count = await async_session.scalar(
        select(func.count()).select_from(IssueFlag).where(IssueFlag.issue_id == issue.id)
    )
    assert count == 1


async def test_a_citizen_flag_still_needs_its_reporter(async_session):
    citizen = await make_async_user(async_session)
    issue = await make_async_issue(async_session, citizen)
    async_session.add(IssueFlag(issue_id=issue.id, reason="spam", reporter_id=None))

    with pytest.raises(IntegrityError):
        await async_session.flush()

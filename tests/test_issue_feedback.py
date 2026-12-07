"""Upvotes, bookmarks and flags on /api/v1 and the legacy /issues paths (B16, B17, B22).

Before this, a bookmark was checked and then inserted, so two taps at once answered 500;
the issue response had no bookmarked flag, so the app fetched 100 bookmarks to find one;
flags could be repeated without limit, a comment flag was not checked against its issue
and was saved without one, which hid it from every scoped admin; upvotes were taken on
deleted issues, and the escalation they triggered alerted only the state admin.
"""

import asyncio
import uuid
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import delete, func, select

from app.constants.enums import UserRole
from app.models.issue_bookmark_model import IssueBookmark
from app.models.issue_comment_model import IssueComment
from app.models.issue_flag_model import IssueFlag
from app.models.issue_model import Issue
from app.models.user_model import User
from app.services import bookmark_service, vote_service
from app.services.vote_service import UPVOTE_ESCALATION_THRESHOLD
from tests.conftest import auth_header
from tests.support.async_db import make_async_issue, make_async_user

pytest_plugins = ["tests.support.async_db", "tests.support.concurrency"]

pytestmark = pytest.mark.asyncio


@pytest.fixture
def side_effects(monkeypatch):
    """The reward and notification calls, recorded instead of run."""
    notify = AsyncMock()
    award = AsyncMock()
    monkeypatch.setattr(vote_service, "notify_about_issue", notify)
    monkeypatch.setattr(vote_service, "award_reward", award)
    return notify, award


async def _count(async_session, model, *conditions) -> int:
    return await async_session.scalar(select(func.count()).select_from(model).where(*conditions))


# ── Upvotes ───────────────────────────────────────────────────────────────────


async def test_upvote_counts_once_when_sent_twice(async_client, async_session, side_effects):
    reporter = await make_async_user(async_session)
    voter = await make_async_user(async_session)
    issue = await make_async_issue(async_session, reporter)
    # Kept apart: SQLAlchemy 2.1 expires the issue in this session when the upvote
    # counter is updated in SQL, and reading it again here would be a lazy load.
    issue_id = issue.id

    first = await async_client.put(f"/api/v1/issues/{issue_id}/upvote", headers=auth_header(voter))
    second = await async_client.put(f"/api/v1/issues/{issue_id}/upvote", headers=auth_header(voter))
    legacy = await async_client.post(f"/issues/{issue_id}/upvote", headers=auth_header(voter))

    assert first.status_code == 200, first.text
    assert second.json()["data"] == {
        "issue_id": str(issue_id),
        "upvote_count": 1,
        "user_upvoted": True,
    }
    assert legacy.status_code == 409
    _, award = side_effects
    assert award.await_count == 1


async def test_upvote_returns_404_for_a_deleted_issue(async_client, async_session, side_effects):
    reporter = await make_async_user(async_session)
    voter = await make_async_user(async_session)
    issue = await make_async_issue(async_session, reporter, is_deleted=True)

    versioned = await async_client.put(
        f"/api/v1/issues/{issue.id}/upvote", headers=auth_header(voter)
    )
    legacy = await async_client.post(f"/issues/{issue.id}/upvote", headers=auth_header(voter))

    assert versioned.status_code == 404
    assert legacy.status_code == 404


async def test_removing_an_upvote_decrements_once(async_client, async_session, side_effects):
    reporter = await make_async_user(async_session)
    voter = await make_async_user(async_session)
    issue = await make_async_issue(async_session, reporter)
    # Kept apart: SQLAlchemy 2.1 expires the issue in this session when the upvote
    # counter is updated in SQL, and reading it again here would be a lazy load.
    issue_id = issue.id
    await async_client.put(f"/api/v1/issues/{issue_id}/upvote", headers=auth_header(voter))

    removed = await async_client.delete(
        f"/api/v1/issues/{issue_id}/upvote", headers=auth_header(voter)
    )
    again = await async_client.delete(
        f"/api/v1/issues/{issue_id}/upvote", headers=auth_header(voter)
    )
    legacy = await async_client.delete(f"/issues/{issue_id}/upvote", headers=auth_header(voter))

    assert removed.json()["data"]["upvote_count"] == 0
    assert again.status_code == 200
    assert again.json()["data"] == {
        "issue_id": str(issue_id),
        "upvote_count": 0,
        "user_upvoted": False,
    }
    assert legacy.status_code == 404


async def test_upvote_escalation_alerts_the_admins_over_the_issues_ward_once(
    async_client, async_session, async_hierarchy, side_effects
):
    places = async_hierarchy
    ward, taluka, district = places["ward"], places["taluka"], places["district"]
    ward_admin = await make_async_user(async_session, UserRole.WARD_ADMIN, ward_id=ward.id)
    taluka_admin = await make_async_user(async_session, UserRole.TALUKA_ADMIN, taluka_id=taluka.id)
    district_admin = await make_async_user(
        async_session, UserRole.DISTRICT_ADMIN, district_id=district.id
    )
    super_admin = await make_async_user(async_session, UserRole.ADMIN)
    elsewhere = await make_async_user(
        async_session, UserRole.WARD_ADMIN, ward_id=places["other_ward"].id
    )
    reporter = await make_async_user(async_session)
    issue = await make_async_issue(
        async_session, reporter, ward_id=ward.id, upvote_count=UPVOTE_ESCALATION_THRESHOLD - 1
    )
    # Kept apart: SQLAlchemy 2.1 expires the issue in this session when the upvote
    # counter is updated in SQL, and reading it again here would be a lazy load.
    issue_id = issue.id

    for _ in range(2):
        voter = await make_async_user(async_session)
        response = await async_client.put(
            f"/api/v1/issues/{issue_id}/upvote", headers=auth_header(voter)
        )
        assert response.status_code == 200, response.text

    notify, _ = side_effects
    alerted = {call.args[2] for call in notify.await_args_list}
    assert alerted == {ward_admin.id, taluka_admin.id, district_admin.id, super_admin.id}
    assert elsewhere.id not in alerted
    escalated = await async_session.scalar(select(Issue.is_escalated).where(Issue.id == issue_id))
    assert escalated is True


# ── Bookmarks ─────────────────────────────────────────────────────────────────


async def test_bookmark_is_idempotent_and_shows_on_the_issue(async_client, async_session):
    reporter = await make_async_user(async_session)
    reader = await make_async_user(async_session)
    issue = await make_async_issue(async_session, reporter)

    first = await async_client.put(
        f"/api/v1/issues/{issue.id}/bookmark", headers=auth_header(reader)
    )
    second = await async_client.put(
        f"/api/v1/issues/{issue.id}/bookmark", headers=auth_header(reader)
    )
    legacy = await async_client.post(f"/issues/{issue.id}/bookmark", headers=auth_header(reader))
    shown = await async_client.get(f"/api/v1/issues/{issue.id}", headers=auth_header(reader))

    assert first.status_code == 200, first.text
    assert second.json()["data"] == {"issue_id": str(issue.id), "user_bookmarked": True}
    assert legacy.status_code == 409
    assert shown.json()["data"]["user_bookmarked"] is True
    assert await _count(async_session, IssueBookmark, IssueBookmark.issue_id == issue.id) == 1

    removed = await async_client.delete(
        f"/api/v1/issues/{issue.id}/bookmark", headers=auth_header(reader)
    )
    hidden = await async_client.get(f"/api/v1/issues/{issue.id}", headers=auth_header(reader))
    assert removed.json()["data"] == {"issue_id": str(issue.id), "user_bookmarked": False}
    assert hidden.json()["data"]["user_bookmarked"] is False


async def test_parallel_bookmarks_of_one_issue_both_succeed(committing_session_factory):
    """Check-then-insert let both requests through the check; the second insert then hit the
    unique constraint and answered 500."""
    reporter = User(id=uuid.uuid4(), phone=f"+9197{uuid.uuid4().int % 10**8:08d}", role="citizen")
    issue = Issue(
        id=uuid.uuid4(),
        reporter_id=reporter.id,
        issue_type="pothole",
        description="bookmark race",
        latitude=22.3,
        longitude=70.8,
        status="open",
        priority="medium",
        severity="medium",
        before_photos=[],
        after_photos=[],
    )
    async with committing_session_factory() as session:
        session.add(reporter)
        await session.flush()
        session.add(issue)
        await session.commit()
    try:

        async def bookmark() -> None:
            async with committing_session_factory() as session:
                user = await session.get(User, reporter.id)
                assert user is not None
                await bookmark_service.add_bookmark(session, issue.id, user)

        await asyncio.gather(bookmark(), bookmark())

        async with committing_session_factory() as session:
            assert await _count(session, IssueBookmark, IssueBookmark.issue_id == issue.id) == 1
    finally:
        async with committing_session_factory() as session:
            await session.execute(delete(Issue).where(Issue.id == issue.id))
            await session.execute(delete(User).where(User.id == reporter.id))
            await session.commit()


# ── Flags ─────────────────────────────────────────────────────────────────────


async def test_flagging_an_issue_twice_is_a_conflict(async_client, async_session):
    reporter = await make_async_user(async_session)
    reader = await make_async_user(async_session)
    issue = await make_async_issue(async_session, reporter)

    first = await async_client.post(
        f"/api/v1/issues/{issue.id}/flags", headers=auth_header(reader), json={"reason": "spam"}
    )
    second = await async_client.post(
        f"/issues/{issue.id}/flag", headers=auth_header(reader), json={"reason": "other"}
    )

    assert first.status_code == 201, first.text
    assert first.json()["data"]["status"] == "pending"
    assert second.status_code == 409
    assert await _count(async_session, IssueFlag, IssueFlag.issue_id == issue.id) == 1


async def test_a_comment_flag_keeps_its_issue_so_scoped_admins_see_it(async_client, async_session):
    """The admin moderation list is scoped by the flag's issue, so a flag without one was
    invisible to every ward, taluka and district admin."""
    reporter = await make_async_user(async_session)
    reader = await make_async_user(async_session)
    issue = await make_async_issue(async_session, reporter)
    comment = IssueComment(issue_id=issue.id, author_id=reporter.id, body="rude words")
    async_session.add(comment)
    await async_session.flush()

    response = await async_client.post(
        f"/issues/{issue.id}/flag",
        headers=auth_header(reader),
        json={"reason": "inappropriate", "comment_id": str(comment.id)},
    )

    assert response.status_code == 201, response.text
    stored_issue_id = await async_session.scalar(
        select(IssueFlag.issue_id).where(IssueFlag.comment_id == comment.id)
    )
    assert stored_issue_id == issue.id


async def test_flagging_a_comment_from_another_issue_returns_404(async_client, async_session):
    reporter = await make_async_user(async_session)
    reader = await make_async_user(async_session)
    issue = await make_async_issue(async_session, reporter)
    other_issue = await make_async_issue(async_session, reporter)
    comment = IssueComment(issue_id=other_issue.id, author_id=reporter.id, body="elsewhere")
    async_session.add(comment)
    await async_session.flush()

    response = await async_client.post(
        f"/api/v1/issues/{issue.id}/flags",
        headers=auth_header(reader),
        json={"reason": "spam", "comment_id": str(comment.id)},
    )

    assert response.status_code == 404


async def test_a_citizen_cannot_flag_an_internal_note(async_client, async_session):
    reporter = await make_async_user(async_session)
    worker = await make_async_user(async_session, UserRole.WORKER)
    issue = await make_async_issue(async_session, reporter, assigned_worker_id=worker.id)
    note = IssueComment(issue_id=issue.id, author_id=worker.id, body="staff", is_internal=True)
    async_session.add(note)
    await async_session.flush()

    response = await async_client.post(
        f"/api/v1/issues/{issue.id}/flags",
        headers=auth_header(reporter),
        json={"reason": "spam", "comment_id": str(note.id)},
    )

    assert response.status_code == 404


async def test_an_unknown_flag_reason_is_rejected(async_client, async_session):
    reporter = await make_async_user(async_session)
    issue = await make_async_issue(async_session, reporter)

    versioned = await async_client.post(
        f"/api/v1/issues/{issue.id}/flags",
        headers=auth_header(reporter),
        json={"reason": "boring"},
    )
    legacy = await async_client.post(
        f"/issues/{issue.id}/flag", headers=auth_header(reporter), json={"reason": "boring"}
    )

    assert versioned.status_code == 422
    assert legacy.status_code == 400

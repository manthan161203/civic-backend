"""Issue comments on /api/v1 and the legacy /issues paths (B15).

Any citizen who can open an issue reads and posts its public comments (decided 2026-12-04);
citizens see workers' public comments; internal notes stay with staff; counts match what the
reader can see; deleted issues have no comments; an in-scope admin may delete a comment.
"""

import pytest
from unittest.mock import AsyncMock

from app.constants.enums import UserRole
from app.models.issue_comment_model import IssueComment
from app.services import comment_service
from tests.conftest import auth_header
from tests.support.async_db import make_async_issue, make_async_user

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio


async def _comment(async_session, issue, author, body, *, is_internal=False, parent=None):
    comment = IssueComment(
        issue_id=issue.id,
        author_id=author.id,
        body=body,
        is_internal=is_internal,
        parent_id=parent.id if parent else None,
    )
    async_session.add(comment)
    await async_session.flush()
    return comment


def _bodies(comments):
    found = []
    for comment in comments:
        found.append(comment["body"])
        found.extend(_bodies(comment.get("replies") or []))
    return found


@pytest.fixture
def no_notifications(monkeypatch):
    sent = AsyncMock()
    monkeypatch.setattr(comment_service, "notify_about_issue", sent)
    return sent


async def test_any_citizen_who_can_open_an_issue_reads_its_comments(async_client, async_session):
    reporter = await make_async_user(async_session)
    neighbour = await make_async_user(async_session)
    issue = await make_async_issue(async_session, reporter)
    await _comment(async_session, issue, reporter, "Still not fixed")

    versioned = await async_client.get(
        f"/api/v1/issues/{issue.id}/comments", headers=auth_header(neighbour)
    )
    legacy = await async_client.get(f"/issues/{issue.id}/comments", headers=auth_header(neighbour))

    assert versioned.status_code == 200, versioned.text
    assert _bodies(versioned.json()["data"]) == ["Still not fixed"]
    assert legacy.status_code == 200
    assert _bodies(legacy.json()) == ["Still not fixed"]


async def test_citizens_see_workers_public_comments_but_not_internal_notes(
    async_client, async_session
):
    reporter = await make_async_user(async_session)
    worker = await make_async_user(async_session, UserRole.WORKER)
    issue = await make_async_issue(async_session, reporter, assigned_worker_id=worker.id)
    await _comment(async_session, issue, worker, "Crew arriving tomorrow")
    await _comment(async_session, issue, worker, "Needs a second crew", is_internal=True)

    as_citizen = await async_client.get(
        f"/api/v1/issues/{issue.id}/comments", headers=auth_header(reporter)
    )
    as_worker = await async_client.get(
        f"/api/v1/issues/{issue.id}/comments", headers=auth_header(worker)
    )

    assert _bodies(as_citizen.json()["data"]) == ["Crew arriving tomorrow"]
    assert sorted(_bodies(as_worker.json()["data"])) == [
        "Crew arriving tomorrow",
        "Needs a second crew",
    ]


async def test_the_comment_count_matches_what_the_reader_can_see(async_client, async_session):
    reporter = await make_async_user(async_session)
    worker = await make_async_user(async_session, UserRole.WORKER)
    issue = await make_async_issue(async_session, reporter, assigned_worker_id=worker.id)
    await _comment(async_session, issue, worker, "Public update")
    await _comment(async_session, issue, worker, "Internal note", is_internal=True)

    as_citizen = await async_client.get(f"/api/v1/issues/{issue.id}", headers=auth_header(reporter))
    as_worker = await async_client.get(f"/api/v1/issues/{issue.id}", headers=auth_header(worker))

    assert as_citizen.json()["data"]["comment_count"] == 1
    assert as_worker.json()["data"]["comment_count"] == 2


async def test_any_citizen_may_comment_but_never_privately(
    async_client, async_session, no_notifications
):
    reporter = await make_async_user(async_session)
    neighbour = await make_async_user(async_session)
    issue = await make_async_issue(async_session, reporter)

    response = await async_client.post(
        f"/api/v1/issues/{issue.id}/comments",
        headers=auth_header(neighbour),
        json={"body": "Same problem on my street", "is_internal": True},
    )

    assert response.status_code == 201, response.text
    assert response.json()["data"]["is_internal"] is False


async def test_a_workers_public_comment_tells_the_reporter(
    async_client, async_session, no_notifications
):
    reporter = await make_async_user(async_session)
    worker = await make_async_user(async_session, UserRole.WORKER)
    issue = await make_async_issue(async_session, reporter, assigned_worker_id=worker.id)

    await async_client.post(
        f"/api/v1/issues/{issue.id}/comments",
        headers=auth_header(worker),
        json={"body": "On site now"},
    )

    [call] = no_notifications.await_args_list
    assert call.args[2] == reporter.id
    assert call.args[3] == "comment"


async def test_a_deleted_issue_has_no_comment_thread(async_client, async_session):
    reporter = await make_async_user(async_session)
    issue = await make_async_issue(async_session, reporter, is_deleted=True)

    response = await async_client.get(
        f"/api/v1/issues/{issue.id}/comments", headers=auth_header(reporter)
    )

    assert response.status_code == 404


async def test_replies_deeper_than_the_limit_are_refused(
    async_client, async_session, no_notifications
):
    reporter = await make_async_user(async_session)
    issue = await make_async_issue(async_session, reporter)
    parent = None
    for depth in range(comment_service.MAX_REPLY_DEPTH):
        parent = await _comment(async_session, issue, reporter, f"level {depth}", parent=parent)

    response = await async_client.post(
        f"/api/v1/issues/{issue.id}/comments",
        headers=auth_header(reporter),
        json={"body": "one level too deep", "parent_id": str(parent.id)},
    )

    assert response.status_code == 422


async def test_an_in_scope_admin_may_delete_a_comment_and_others_may_not(
    async_client, async_session, async_hierarchy
):
    reporter = await make_async_user(async_session)
    neighbour = await make_async_user(async_session)
    ward_admin = await make_async_user(
        async_session,
        UserRole.WARD_ADMIN,
        ward_id=async_hierarchy["ward"].id,
        taluka_id=async_hierarchy["taluka"].id,
        district_id=async_hierarchy["district"].id,
    )
    other_ward_admin = await make_async_user(
        async_session,
        UserRole.WARD_ADMIN,
        ward_id=async_hierarchy["other_ward"].id,
        taluka_id=async_hierarchy["other_taluka"].id,
        district_id=async_hierarchy["other_district"].id,
    )
    issue = await make_async_issue(async_session, reporter, ward_id=async_hierarchy["ward"].id)
    comment = await _comment(async_session, issue, reporter, "Rude remark")
    path = f"/api/v1/issues/{issue.id}/comments/{comment.id}"

    by_neighbour = await async_client.delete(path, headers=auth_header(neighbour))
    by_other_admin = await async_client.delete(path, headers=auth_header(other_ward_admin))
    by_admin = await async_client.delete(path, headers=auth_header(ward_admin))

    assert by_neighbour.status_code == 403
    assert by_other_admin.status_code == 404
    assert by_admin.status_code == 204


async def test_the_assigned_worker_may_comment_and_another_worker_may_not(
    async_client, async_session, no_notifications
):
    reporter = await make_async_user(async_session)
    worker = await make_async_user(async_session, UserRole.WORKER)
    other_worker = await make_async_user(async_session, UserRole.WORKER)
    issue = await make_async_issue(
        async_session, reporter, assigned_worker_id=worker.id, status="assigned"
    )

    assigned = await async_client.post(
        f"/issues/{issue.id}/comments", headers=auth_header(worker), json={"body": "on my way"}
    )
    other = await async_client.post(
        f"/issues/{issue.id}/comments", headers=auth_header(other_worker), json={"body": "nosy"}
    )

    assert assigned.status_code == 201, assigned.text
    assert other.status_code == 403


async def test_the_comment_listing_is_bounded(async_client, async_session):
    reporter = await make_async_user(async_session)
    issue = await make_async_issue(async_session, reporter)
    for number in range(30):
        await _comment(async_session, issue, reporter, f"comment {number}")

    response = await async_client.get(
        f"/issues/{issue.id}/comments", headers=auth_header(reporter), params={"limit": 10}
    )

    assert response.status_code == 200
    assert len(response.json()) == 10


async def test_a_workers_public_comment_saves_a_notification_for_the_reporter(
    async_client, async_session
):
    """The notification ran without its type and failed inside the side-effect wrapper,
    which only logged it; the mocked test above could not see that."""
    from sqlalchemy import select

    from app.models.notification_model import Notification

    reporter = await make_async_user(async_session)
    worker = await make_async_user(async_session, UserRole.WORKER)
    issue = await make_async_issue(async_session, reporter, assigned_worker_id=worker.id)

    response = await async_client.post(
        f"/api/v1/issues/{issue.id}/comments",
        headers=auth_header(worker),
        json={"body": "Crew booked"},
    )

    assert response.status_code == 201, response.text
    saved_types = (
        await async_session.scalars(
            select(Notification.type).where(Notification.user_id == reporter.id)
        )
    ).all()
    assert saved_types == ["status_update"]

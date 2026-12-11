"""An admin's issue list and issue actions, on /api/v1/admin/issues and the legacy paths.

Before this:
- assign and reassign were two rules: assign ignored the workers who had turned the issue
  down, and both pulled a resolved or closed issue back to "assigned";
- deleted issues could be assigned, escalated and unblocked;
- unblocking a task with a worker, and replying to a block, saved and then answered 500,
  because the message templates did not exist; the bulk unblock told no worker;
- /me/scope loaded every district, taluka and ward in the state to name three of them.

The list cases are ported from the sync tests in test_issue_status_filters.py,
test_admin_contract_gaps.py, test_admin_insights.py and test_issue_reporter_privacy.py,
which the moved routes no longer read.
"""

from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.constants.enums import UserRole
from app.core.time import now_utc
from app.models.issue_model import Issue
from app.models.issue_comment_model import IssueComment
from app.models.notification_model import Notification
from app.services import admin_issue_service, issue_command_service
from tests.conftest import auth_header
from tests.support.async_db import make_async_issue, make_async_user

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio

REPORTER_PHONE = "+919812345678"


@pytest.fixture
def notify(monkeypatch):
    captured = AsyncMock()
    monkeypatch.setattr(admin_issue_service, "notify_about_issue", captured)
    # Assigning tells the worker through issue_command_service.announce_assignment.
    monkeypatch.setattr(issue_command_service, "notify_about_issue", captured)
    return captured


@pytest_asyncio.fixture
async def area(async_session, async_hierarchy):
    """A ward admin, a reporter, and an online worker in the admin's ward."""
    ward = async_hierarchy["ward"]
    return dict(
        ward=ward,
        other_ward=async_hierarchy["other_ward"],
        admin=await make_async_user(async_session, UserRole.WARD_ADMIN, ward_id=ward.id),
        reporter=await make_async_user(async_session, phone=REPORTER_PHONE),
        worker=await make_async_user(
            async_session, UserRole.WORKER, ward_id=ward.id, is_online=True, is_available=True
        ),
    )


async def _issue(async_session, area, **fields):
    fields.setdefault("ward_id", area["ward"].id)
    return await make_async_issue(async_session, area["reporter"], **fields)


async def _row(async_session, issue_id):
    return await async_session.scalar(
        select(Issue).where(Issue.id == issue_id).execution_options(populate_existing=True)
    )


async def _list(async_client, admin, path="/api/v1/admin/issues", **params):
    response = await async_client.get(path, params=params, headers=auth_header(admin))
    assert response.status_code == 200, response.text
    body = response.json()
    return body["data"] if "data" in body else body


def _descriptions(page):
    return {item["description"] for item in page["items"]}


# ── The list ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("bad_status", ["escalated", "blocked"])
async def test_admin_list_returns_422_for_a_flag_sent_as_a_status(async_client, area, bad_status):
    response = await async_client.get(
        "/api/v1/admin/issues", params={"status": bad_status}, headers=auth_header(area["admin"])
    )

    assert response.status_code == 422


async def test_admin_list_filters_compose_and_stay_inside_the_area(
    async_client, async_session, area
):
    await _issue(async_session, area, description="both", status="in_progress", is_escalated=True)
    await _issue(async_session, area, description="escalated-open", is_escalated=True)
    await _issue(async_session, area, description="blocked", is_blocked=True)
    await _issue(
        async_session,
        area,
        description="elsewhere",
        status="in_progress",
        is_escalated=True,
        ward_id=area["other_ward"].id,
    )

    both = await _list(async_client, area["admin"], is_escalated=True, status="in_progress")
    blocked = await _list(async_client, area["admin"], "/api/v1/admin/issues", is_blocked=True)

    assert _descriptions(both) == {"both"}
    assert _descriptions(blocked) == {"blocked"}


async def test_admin_list_search_and_ai_flags(async_client, async_session, area):
    await _issue(async_session, area, description="Pothole near the school", ai_confidence=0.2)
    await _issue(async_session, area, description="Streetlight flickering", ai_confidence=0.9)
    await _issue(async_session, area, description="Drain", ai_resolution_quality="poor")

    searched = await _list(async_client, area["admin"], search="pothole")
    low = await _list(async_client, area["admin"], ai_flag="low_confidence")
    poor = await _list(
        async_client, area["admin"], "/api/v1/admin/issues", ai_flag="poor_resolution"
    )
    nonsense = await async_client.get(
        "/api/v1/admin/issues", params={"ai_flag": "nonsense"}, headers=auth_header(area["admin"])
    )

    assert _descriptions(searched) == {"Pothole near the school"}
    assert _descriptions(low) == {"Pothole near the school"}
    assert _descriptions(poor) == {"Drain"}
    assert nonsense.status_code == 422


async def test_admin_list_carries_the_reporter_phone_and_pages(async_client, async_session, area):
    for _ in range(3):
        await _issue(async_session, area)

    page = await _list(async_client, area["admin"], page=2, size=2)

    assert REPORTER_PHONE in str(page["items"])
    assert (page["page"], page["size"], page["total"]) == (2, 2, 3)


async def test_admin_list_returns_422_for_an_unknown_priority(async_client, area):
    response = await async_client.get(
        "/api/v1/admin/issues", params={"priority": "whenever"}, headers=auth_header(area["admin"])
    )

    assert response.status_code == 422


async def test_admin_list_returns_403_for_a_citizen(async_client, area):
    response = await async_client.get("/api/v1/admin/issues", headers=auth_header(area["reporter"]))

    assert response.status_code == 403


# ── Assigning ─────────────────────────────────────────────────────────────────


async def test_assigning_a_worker_sets_the_issue_assigned_and_tells_them(
    async_client, async_session, area, notify
):
    issue = await _issue(async_session, area)

    response = await async_client.post(
        f"/api/v1/admin/issues/{issue.id}/assign",
        headers=auth_header(area["admin"]),
        json={"worker_id": str(area["worker"].id)},
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"]["status"] == "assigned"
    assert response.json()["data"]["reporter"]["phone"] == REPORTER_PHONE
    assert notify.await_args.args[2] == area["worker"].id


async def test_assigning_a_resolved_issue_returns_400(async_client, async_session, area, notify):
    issue = await _issue(async_session, area, status="resolved", resolved_at=now_utc())

    response = await async_client.post(
        f"/api/v1/admin/issues/{issue.id}/assign",
        headers=auth_header(area["admin"]),
        json={"worker_id": str(area["worker"].id)},
    )

    assert response.status_code == 400
    assert (await _row(async_session, issue.id)).status == "resolved"


async def test_assigning_a_worker_who_turned_the_issue_down_returns_400(
    async_client, async_session, area, notify
):
    issue = await _issue(async_session, area, rejected_by_ids=[str(area["worker"].id)])

    response = await async_client.post(
        f"/api/v1/admin/issues/{issue.id}/assign",
        headers=auth_header(area["admin"]),
        json={"worker_id": str(area["worker"].id)},
    )

    assert response.status_code == 400


async def test_assigning_a_worker_outside_the_area_returns_403(
    async_client, async_session, area, notify
):
    issue = await _issue(async_session, area)
    outsider = await make_async_user(
        async_session,
        UserRole.WORKER,
        ward_id=area["other_ward"].id,
        is_online=True,
        is_available=True,
    )

    response = await async_client.post(
        f"/api/v1/admin/issues/{issue.id}/assign",
        headers=auth_header(area["admin"]),
        json={"worker_id": str(outsider.id)},
    )

    assert response.status_code == 403


@pytest.mark.parametrize("action", ["assign", "escalate"])
async def test_a_deleted_or_out_of_area_issue_is_not_found(
    async_client, async_session, area, notify, action
):
    deleted = await _issue(async_session, area, is_deleted=True)
    elsewhere = await _issue(async_session, area, ward_id=area["other_ward"].id)
    body = {"worker_id": str(area["worker"].id)}

    for issue in (deleted, elsewhere):
        response = await async_client.post(
            f"/api/v1/admin/issues/{issue.id}/{action}",
            headers=auth_header(area["admin"]),
            json=body,
        )
        assert response.status_code == 404, action


async def test_escalating_and_deleting_an_issue(async_client, async_session, area):
    issue = await _issue(async_session, area)
    headers = auth_header(area["admin"])

    escalated = await async_client.post(
        f"/api/v1/admin/issues/{issue.id}/escalate", headers=headers
    )
    again = await async_client.post(f"/api/v1/admin/issues/{issue.id}/escalate", headers=headers)
    deleted = await async_client.delete(f"/api/v1/admin/issues/{issue.id}", headers=headers)

    assert escalated.json()["data"]["is_escalated"] is True
    assert again.status_code == 400
    assert deleted.status_code == 204
    assert (await _row(async_session, issue.id)).is_deleted is True


# ── Blocked tasks ─────────────────────────────────────────────────────────────


async def test_unblocking_a_task_clears_it_and_tells_the_worker(
    async_client, async_session, area, notify
):
    issue = await _issue(
        async_session,
        area,
        status="in_progress",
        assigned_worker_id=area["worker"].id,
        is_blocked=True,
        blocked_at=now_utc(),
    )

    response = await async_client.post(
        f"/api/v1/admin/issues/{issue.id}/unblock",
        json={"admin_notes": "Crane is on site"},
        headers=auth_header(area["admin"]),
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"]["is_blocked"] is False
    assert notify.await_args.args[2:4] == (area["worker"].id, "unblocked")


async def test_the_unblock_and_reply_templates_exist(async_session):
    """Both keys were missing, so the routes answered 500 after saving."""
    from app.services.notification_service import _localize

    _localize("en", "unblocked", issue_type="pothole", ward="W", admin_note="go")
    _localize("gu", "block_response", message="Crane tomorrow", proceed_note="")


async def test_replying_to_a_block_keeps_it_blocked(async_client, async_session, area, notify):
    issue = await _issue(
        async_session,
        area,
        status="in_progress",
        assigned_worker_id=area["worker"].id,
        is_blocked=True,
    )

    response = await async_client.post(
        f"/api/v1/admin/issues/{issue.id}/block-responses",
        headers=auth_header(area["admin"]),
        json={"message": "Crane arrives tomorrow", "can_proceed": False},
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"]["is_blocked"] is True
    assert response.json()["data"]["resolution_notes"] is None
    assert notify.await_args.args[2:4] == (area["worker"].id, "block_response")


async def _blocked_task(async_session, area):
    return await _issue(
        async_session,
        area,
        status="in_progress",
        assigned_worker_id=area["worker"].id,
        is_blocked=True,
        blocked_at=now_utc(),
        blocked_reason="Need a crane",
    )


async def test_block_reply_that_lets_the_worker_proceed_clears_the_block(
    async_client, async_session, area, notify
):
    """B46: "Yes, they can proceed" saved a note and left the task blocked."""
    issue = await _blocked_task(async_session, area)

    response = await async_client.post(
        f"/api/v1/admin/issues/{issue.id}/block-responses",
        headers=auth_header(area["admin"]),
        json={"message": "Use the cold mix", "resources_provided": "cold mix", "can_proceed": True},
    )

    assert response.status_code == 200, response.text
    row = await _row(async_session, issue.id)
    assert row.is_blocked is False
    assert row.unblocked_at is not None
    assert row.unblocked_by_id == area["admin"].id
    assert row.block_resolved_by == "block_response"
    assert row.admin_unblock_note == "Use the cold mix\nResources provided: cold mix"
    assert notify.await_count == 1
    assert notify.await_args.args[2:4] == (area["worker"].id, "block_response")
    assert notify.await_args.kwargs["proceed_note"] == " You can proceed with the task."


@pytest.mark.parametrize("can_proceed", [False, True])
async def test_block_reply_is_an_internal_comment_citizens_cannot_read(
    async_client, async_session, area, notify, can_proceed
):
    """B52: the reply was appended to resolution_notes, which every citizen reads."""
    issue = await _blocked_task(async_session, area)
    stranger = await make_async_user(async_session)
    reply = "Private: the contractor owes us money"

    response = await async_client.post(
        f"/api/v1/admin/issues/{issue.id}/block-responses",
        headers=auth_header(area["admin"]),
        json={"message": reply, "can_proceed": can_proceed},
    )
    assert response.status_code == 200, response.text

    comments = (
        await async_session.scalars(select(IssueComment).where(IssueComment.issue_id == issue.id))
    ).all()
    assert [(comment.body, comment.is_internal) for comment in comments] == [(reply, True)]
    assert (await _row(async_session, issue.id)).resolution_notes is None
    for citizen in (area["reporter"], stranger):
        shown = await async_client.get(f"/api/v1/issues/{issue.id}", headers=auth_header(citizen))
        thread = await async_client.get(
            f"/api/v1/issues/{issue.id}/comments", headers=auth_header(citizen)
        )
        assert shown.status_code == thread.status_code == 200
        assert reply not in shown.text
        assert reply not in thread.text
    worker_thread = await async_client.get(
        f"/api/v1/issues/{issue.id}/comments", headers=auth_header(area["worker"])
    )
    assert reply in worker_thread.text


# ── Telling the reporter (B43) ────────────────────────────────────────────────


async def test_assigning_an_issue_with_no_worker_tells_the_reporter_once(
    async_client, async_session, area
):
    """The reporter was never told; only an SMS was queued, and SMS is off."""
    issue = await _issue(async_session, area)
    second_worker = await make_async_user(
        async_session, UserRole.WORKER, ward_id=area["ward"].id, is_online=True, is_available=True
    )

    first = await async_client.post(
        f"/api/v1/admin/issues/{issue.id}/assign",
        headers=auth_header(area["admin"]),
        json={"worker_id": str(area["worker"].id)},
    )
    reassigned = await async_client.post(
        f"/api/v1/admin/issues/{issue.id}/assign",
        headers=auth_header(area["admin"]),
        json={"worker_id": str(second_worker.id)},
    )

    assert first.status_code == reassigned.status_code == 200, reassigned.text
    notices = (
        await async_session.execute(
            select(Notification.title, Notification.issue_id, Notification.action_type).where(
                Notification.user_id == area["reporter"].id
            )
        )
    ).all()
    assert notices == [("A worker has your issue", issue.id, "open_issue")]


# ── One issue (C19) ───────────────────────────────────────────────────────────


async def test_admin_issue_returns_200_in_scope_and_404_outside_it(
    async_client, async_session, area
):
    """The console could open only an issue on the list page it had loaded."""
    mine = await _issue(async_session, area, description="mine")
    elsewhere = await _issue(async_session, area, ward_id=area["other_ward"].id)
    deleted = await _issue(async_session, area, is_deleted=True)
    headers = auth_header(area["admin"])

    found = await async_client.get(f"/api/v1/admin/issues/{mine.id}", headers=headers)
    outside = await async_client.get(f"/api/v1/admin/issues/{elsewhere.id}", headers=headers)
    gone = await async_client.get(f"/api/v1/admin/issues/{deleted.id}", headers=headers)
    as_worker = await async_client.get(
        f"/api/v1/admin/issues/{mine.id}", headers=auth_header(area["worker"])
    )

    assert found.status_code == 200, found.text
    listed = await _list(async_client, area["admin"])
    [same_in_list] = [item for item in listed["items"] if item["id"] == str(mine.id)]
    assert found.json()["data"] == same_in_list
    assert found.json()["data"]["reporter"]["phone"] == REPORTER_PHONE
    assert (outside.status_code, gone.status_code, as_worker.status_code) == (404, 404, 403)


async def test_admin_issue_static_paths_still_win_over_the_issue_id(async_client, area):
    headers = auth_header(area["admin"])

    blocked = await async_client.get("/api/v1/admin/issues/blocked", headers=headers)
    exported = await async_client.get("/api/v1/admin/issues/export", headers=headers)

    assert (blocked.status_code, exported.status_code) == (200, 200)


async def test_bulk_unblock_stays_in_the_area_and_tells_each_worker(
    async_client, async_session, area, notify
):
    mine = await _issue(
        async_session,
        area,
        assigned_worker_id=area["worker"].id,
        status="in_progress",
        is_blocked=True,
    )
    elsewhere = await _issue(async_session, area, ward_id=area["other_ward"].id, is_blocked=True)
    not_blocked = await _issue(async_session, area)

    response = await async_client.post(
        "/api/v1/admin/issues/bulk-unblock",
        json={
            "issue_ids": [str(mine.id), str(elsewhere.id), str(not_blocked.id)],
            "admin_notes": "Equipment available",
        },
        headers=auth_header(area["admin"]),
    )

    assert response.status_code == 200, response.text
    body = response.json()["data"]
    assert (body["unblocked_count"], body["total_requested"], len(body["errors"])) == (1, 3, 2)
    assert (await _row(async_session, elsewhere.id)).is_blocked is True
    assert [call.args[2] for call in notify.await_args_list] == [area["worker"].id]


async def test_blocked_list_is_longest_first_with_hours(async_client, async_session, area):
    await _issue(async_session, area, description="recent", is_blocked=True, blocked_at=now_utc())
    await _issue(
        async_session,
        area,
        description="old",
        is_blocked=True,
        blocked_at=now_utc().replace(year=2026, month=1, day=1),
    )

    page = await _list(async_client, area["admin"], "/api/v1/admin/issues/blocked")

    assert [item["description"] for item in page["items"]] == ["old", "recent"]
    assert page["items"][0]["blocked_duration_hours"] > 24


# ── Scope ─────────────────────────────────────────────────────────────────────


async def test_scope_names_the_admins_ward_taluka_and_district(async_client, area, async_hierarchy):
    response = await async_client.get("/api/v1/admin/me/scope", headers=auth_header(area["admin"]))

    scope = response.json()["data"]
    assert (scope["ward_name"], scope["taluka_name"], scope["district_name"]) == (
        "Test Ward",
        "Test Taluka",
        "Test District",
    )
    assert scope["district_id"] == str(async_hierarchy["district"].id)


async def test_scope_is_for_admins_only(async_client, area):
    response = await async_client.get("/api/v1/admin/me/scope", headers=auth_header(area["worker"]))

    assert response.status_code == 403

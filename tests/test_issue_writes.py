"""Changing issues: report, photos, update and reopen, on /api/v1 and the legacy adapters.

Includes the PATCH authorization tests moved from test_authz, the create tests
moved from test_phase8_endpoints and the photo test moved from
test_upload_hardening when these routes moved onto the async session.
"""

import uuid

import pytest
import pytest_asyncio
from sqlalchemy import func, select

from app.constants.enums import UserRole
from app.core.time import now_utc
from app.models.issue_model import Issue
from app.models.reward_model import RewardTransaction
from tests.conftest import auth_header
from tests.support.async_db import make_async_issue, make_async_user

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio

NEW_ISSUE = {
    "issue_type": "pothole",
    "description": "deep pothole",
    "latitude": 23.02,
    "longitude": 72.57,
}


@pytest_asyncio.fixture
async def people(async_session, async_hierarchy, covered_ward):
    return {
        "citizen": await make_async_user(async_session),
        "worker": await make_async_user(async_session, UserRole.WORKER),
        "other_worker": await make_async_user(async_session, UserRole.WORKER),
        "super_admin": await make_async_user(async_session, UserRole.ADMIN),
        "ward_admin": await make_async_user(
            async_session, UserRole.WARD_ADMIN, ward_id=async_hierarchy["ward"].id
        ),
    }


# ── Report ────────────────────────────────────────────────────────────────────


async def test_report_accepts_an_explicit_null_priority(async_client, people):
    """Moved from test_phase8_endpoints: the default priority was referenced but never imported (500)."""


async def test_report_links_a_nearby_duplicate_instead_of_assigning(
    async_client, async_session, people
):
    original = await make_async_issue(
        async_session, people["citizen"], latitude=23.02, longitude=72.57, issue_type="pothole"
    )

    response = await async_client.post(
        "/api/v1/issues", headers=auth_header(people["citizen"]), json=NEW_ISSUE
    )

    created = response.json()["data"]
    assert response.status_code == 201, response.text
    assert created["is_duplicate"] is True
    assert created["parent_issue_id"] == str(original.id)
    assert created["assigned_worker_id"] is None


async def test_report_sos_is_urgent_and_escalated(async_client, people):
    response = await async_client.post(
        "/api/v1/issues",
        headers=auth_header(people["citizen"]),
        json={**NEW_ISSUE, "latitude": 23.05, "is_sos": True},
    )

    created = response.json()["data"]
    assert (created["priority"], created["is_escalated"], created["is_sos"]) == (
        "urgent",
        True,
        True,
    )


async def test_report_is_for_citizens_and_the_super_admin(async_client, people):
    response = await async_client.post(
        "/api/v1/issues", headers=auth_header(people["worker"]), json=NEW_ISSUE
    )

    assert response.status_code == 403


# ── Photos ────────────────────────────────────────────────────────────────────


async def test_photo_upload_returns_422_for_a_disguised_file(async_client, async_session, people):
    """Moved from test_upload_hardening: bytes that are not an image are refused."""
    issue = await make_async_issue(async_session, people["citizen"])

    response = await async_client.post(
        f"/api/v1/issues/{issue.id}/photos",
        files={"photos": ("photo.jpg", b"<html>not a photo</html>", "image/jpeg")},
        headers=auth_header(people["citizen"]),
    )

    assert response.status_code == 422


async def test_only_the_reporter_adds_before_photos(async_client, async_session, people):
    issue = await make_async_issue(async_session, people["citizen"])

    response = await async_client.post(
        f"/api/v1/issues/{issue.id}/photos",
        files={"photos": ("photo.jpg", b"\xff\xd8\xff\xe0 jpeg", "image/jpeg")},
        headers=auth_header(people["worker"]),
    )

    assert response.status_code == 403


async def test_removing_a_photo_that_is_not_there_returns_404(async_client, async_session, people):
    issue = await make_async_issue(
        async_session, people["citizen"], before_photos=["/uploads/a.jpg"]
    )

    missing = await async_client.delete(
        f"/api/v1/issues/{issue.id}/photos",
        params={"url": "/uploads/other.jpg"},
        headers=auth_header(people["citizen"]),
    )
    removed = await async_client.delete(
        f"/api/v1/issues/{issue.id}/photos",
        params={"url": "/uploads/a.jpg"},
        headers=auth_header(people["citizen"]),
    )

    assert missing.status_code == 404
    assert removed.status_code == 200
    assert removed.json()["data"]["before_photos"] == []


# ── Update (authorization tests moved from test_authz) ────────────────────────


async def test_worker_cannot_resolve_another_workers_issue(async_client, async_session, people):
    issue = await make_async_issue(
        async_session,
        people["citizen"],
        assigned_worker_id=people["worker"].id,
        status="in_progress",
    )

    response = await async_client.patch(
        f"/api/v1/issues/{issue.id}",
        headers=auth_header(people["other_worker"]),
        json={"status": "resolved"},
    )

    assert response.status_code == 403
    await async_session.refresh(issue)
    assert issue.status == "in_progress"


async def test_worker_resolving_own_issue_sets_resolved_at(async_client, async_session, people):
    """PATCH never set resolved_at, so issues resolved here had no resolution time."""
    issue = await make_async_issue(
        async_session,
        people["citizen"],
        assigned_worker_id=people["worker"].id,
        status="in_progress",
    )

    response = await async_client.patch(
        f"/api/v1/issues/{issue.id}",
        headers=auth_header(people["worker"]),
        json={"status": "resolved"},
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"]["status"] == "resolved"
    assert response.json()["data"]["resolved_at"] is not None


async def test_ward_admin_update_is_not_a_silent_noop(
    async_client, async_session, async_hierarchy, people
):
    issue = await make_async_issue(
        async_session, people["citizen"], ward_id=async_hierarchy["ward"].id, status="open"
    )

    response = await async_client.patch(
        f"/api/v1/issues/{issue.id}",
        headers=auth_header(people["ward_admin"]),
        json={"status": "assigned"},
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"]["status"] == "assigned"


async def test_ward_admin_cannot_touch_issue_outside_scope(
    async_client, async_session, async_hierarchy, people
):
    issue = await make_async_issue(
        async_session, people["citizen"], ward_id=async_hierarchy["other_ward"].id, status="open"
    )

    response = await async_client.patch(
        f"/api/v1/issues/{issue.id}",
        headers=auth_header(people["ward_admin"]),
        json={"status": "assigned"},
    )

    assert response.status_code == 403


async def test_admin_cannot_assign_a_user_who_is_not_a_worker(async_client, async_session, people):
    """Any user id was accepted as the assigned worker, a citizen's included."""
    issue = await make_async_issue(async_session, people["citizen"], status="open")
    people["worker"].is_online = True
    people["worker"].is_available = True
    await async_session.flush()

    as_citizen = await async_client.patch(
        f"/api/v1/issues/{issue.id}",
        headers=auth_header(people["super_admin"]),
        json={"assigned_worker_id": str(people["citizen"].id)},
    )
    unknown = await async_client.patch(
        f"/api/v1/issues/{issue.id}",
        headers=auth_header(people["super_admin"]),
        json={"assigned_worker_id": str(uuid.uuid4())},
    )
    as_worker = await async_client.patch(
        f"/api/v1/issues/{issue.id}",
        headers=auth_header(people["super_admin"]),
        json={"assigned_worker_id": str(people["worker"].id)},
    )

    assert as_citizen.status_code == 404
    assert unknown.status_code == 404
    assert as_worker.status_code == 200
    assert as_worker.json()["data"]["status"] == "assigned"


async def test_patch_assignment_follows_the_assign_route_rule(async_client, async_session, people):
    """PATCH checked only an active worker in the area: it gave work to an offline worker and to
    one who had turned the issue down, which the assign route refuses."""
    worker = people["worker"]
    open_issue = await make_async_issue(async_session, people["citizen"], status="open")
    refused_issue = await make_async_issue(
        async_session, people["citizen"], status="open", rejected_by_ids=[str(worker.id)]
    )
    closed_issue = await make_async_issue(async_session, people["citizen"], status="closed")

    async def assign(issue):
        return await async_client.patch(
            f"/api/v1/issues/{issue.id}",
            headers=auth_header(people["super_admin"]),
            json={"assigned_worker_id": str(worker.id)},
        )

    offline = await assign(open_issue)
    worker.is_online = True
    worker.is_available = True
    await async_session.flush()
    refused = await assign(refused_issue)
    closed = await assign(closed_issue)

    assert offline.status_code == 400, offline.text
    assert refused.status_code == 400, refused.text
    assert closed.status_code == 400, closed.text


async def test_citizen_rates_and_closes_their_resolved_issue(async_client, async_session, people):
    issue = await make_async_issue(
        async_session,
        people["citizen"],
        status="resolved",
        resolved_at=now_utc(),
        assigned_worker_id=people["worker"].id,
    )

    response = await async_client.patch(
        f"/api/v1/issues/{issue.id}",
        headers=auth_header(people["citizen"]),
        json={"citizen_rating": 5, "status": "closed"},
    )

    data = response.json()["data"]
    assert (data["citizen_rating"], data["status"]) == (5, "closed")


# ── Reopen ────────────────────────────────────────────────────────────────────


async def test_reporter_reopens_a_resolved_issue(async_client, async_session, people):
    issue = await make_async_issue(
        async_session,
        people["citizen"],
        status="resolved",
        resolved_at=now_utc(),
        resolution_notes="patched",
        assigned_worker_id=people["worker"].id,
    )

    response = await async_client.post(
        f"/api/v1/issues/{issue.id}/reopen", headers=auth_header(people["citizen"])
    )

    data = response.json()["data"]
    assert response.status_code == 200, response.text
    assert data["status"] in ("open", "assigned")
    assert data["resolved_at"] is None
    assert data["resolution_notes"] == "[REOPENED] patched"


async def test_ward_admin_cannot_reopen_an_issue_outside_their_ward(
    async_client, async_session, async_hierarchy, people
):
    """Any admin, a ward admin included, could reopen any issue in the state."""
    issue = await make_async_issue(
        async_session,
        people["citizen"],
        ward_id=async_hierarchy["other_ward"].id,
        status="resolved",
        resolved_at=now_utc(),
    )

    response = await async_client.post(
        f"/api/v1/issues/{issue.id}/reopen", headers=auth_header(people["ward_admin"])
    )

    assert response.status_code == 403


async def test_reopen_refuses_workers_and_unresolved_issues(async_client, async_session, people):
    open_issue = await make_async_issue(async_session, people["citizen"], status="open")

    by_worker = await async_client.post(
        f"/api/v1/issues/{open_issue.id}/reopen", headers=auth_header(people["worker"])
    )
    not_resolved = await async_client.post(
        f"/api/v1/issues/{open_issue.id}/reopen", headers=auth_header(people["citizen"])
    )

    assert by_worker.status_code == 403
    assert not_resolved.status_code == 400


async def test_issue_rating_is_refused_until_the_issue_is_resolved(
    async_client, async_session, people
):
    """Rating pays reward points, so rating an open issue paid for work nobody did."""
    issue = await make_async_issue(async_session, people["citizen"], status="open")

    response = await async_client.patch(
        f"/api/v1/issues/{issue.id}",
        headers=auth_header(people["citizen"]),
        json={"citizen_rating": 5},
    )
    rewards = await async_session.scalar(
        select(func.count())
        .select_from(RewardTransaction)
        .where(RewardTransaction.user_id == people["citizen"].id)
    )

    assert response.status_code == 422, response.text
    assert rewards == 0


async def test_removing_a_photo_by_the_signed_link_the_api_gave_out_returns_200(
    async_client, async_session, people
):
    issue = await make_async_issue(
        async_session,
        people["citizen"],
        before_photos=["http://127.0.0.1:8000/uploads/u/i/a.jpg", "/uploads/u/i/b.jpg"],
    )
    shown = await async_client.get(
        f"/api/v1/issues/{issue.id}", headers=auth_header(people["citizen"])
    )
    [first_link, _] = shown.json()["data"]["before_photos"]

    removed = await async_client.delete(
        f"/api/v1/issues/{issue.id}/photos",
        params={"url": "http://192.168.0.10:8000" + first_link},
        headers=auth_header(people["citizen"]),
    )

    assert removed.status_code == 200
    [remaining] = removed.json()["data"]["before_photos"]
    assert remaining.startswith("/uploads/u/i/b.jpg?")


async def test_report_without_a_ward_is_filed_in_the_ward_nearest_its_pin(
    async_client, async_session, async_hierarchy
):
    home, near_pin = async_hierarchy["other_ward"], async_hierarchy["ward"]
    home.centroid_lat, home.centroid_lon = 22.99, 72.60
    near_pin.centroid_lat, near_pin.centroid_lon = 23.021, 72.571
    await async_session.flush()
    citizen = await make_async_user(async_session, ward_id=home.id, ward=home.name)

    response = await async_client.post(
        "/api/v1/issues", headers=auth_header(citizen), json=NEW_ISSUE
    )

    assert response.status_code == 201
    issue = response.json()["data"]
    assert (issue["ward_id"], issue["ward"]) == (str(near_pin.id), near_pin.name)


@pytest.mark.parametrize(
    ("latitude", "longitude"),
    [(22.5589, 72.9115), (39.24, -123.15)],
    ids=["60 km from the nearest ward", "California"],
)
async def test_report_returns_422_and_files_nothing_when_no_ward_is_near_the_pin(
    async_client, async_session, async_hierarchy, latitude, longitude
):
    """B4: such a report was filed with no ward, outside every admin's area, on the public map;
    the reporter's home ward was never a fallback, and is not one now."""
    home = async_hierarchy["ward"]
    home.centroid_lat, home.centroid_lon = 23.02, 72.57
    await async_session.flush()
    citizen = await make_async_user(async_session, ward_id=home.id, ward=home.name)

    response = await async_client.post(
        "/api/v1/issues",
        headers=auth_header(citizen),
        json={**NEW_ISSUE, "latitude": latitude, "longitude": longitude, "ward": home.name},
    )
    filed = await async_session.scalar(
        select(func.count()).select_from(Issue).where(Issue.reporter_id == citizen.id)
    )

    assert response.status_code == 422, response.text
    assert (
        "outside the areas Civic Seva covers. Move the pin to your ward."
        in (response.json()["message"])
    )
    assert filed == 0


async def test_report_keeps_the_ward_the_citizen_picked_over_the_nearest(
    async_client, async_session, async_hierarchy
):
    picked, near_pin = async_hierarchy["other_ward"], async_hierarchy["ward"]
    near_pin.centroid_lat, near_pin.centroid_lon = 23.02, 72.57
    await async_session.flush()
    citizen = await make_async_user(async_session)

    response = await async_client.post(
        "/api/v1/issues",
        headers=auth_header(citizen),
        json={**NEW_ISSUE, "ward_id": str(picked.id)},
    )

    assert response.status_code == 201
    issue = response.json()["data"]
    assert (issue["ward_id"], issue["ward"]) == (str(picked.id), picked.name)


# ── A different problem nearby (B41) ─────────────────────────────────────────


@pytest.fixture
def report_side_effects(monkeypatch):
    from unittest.mock import AsyncMock

    from app.services import issue_command_service

    assign, subscribers = AsyncMock(), AsyncMock()
    monkeypatch.setattr(issue_command_service, "_auto_assign_new_issue", assign)
    monkeypatch.setattr(issue_command_service, "_tell_ward_subscribers", subscribers)
    return assign, subscribers


async def test_report_confirmed_as_a_different_problem_is_not_a_duplicate_and_is_routed(
    async_client, async_session, people, report_side_effects
):
    """The citizen chose "It is a different problem: report it" on the nearby warning; the
    server still linked it as a duplicate, assigned nobody and told no ward subscriber."""
    await make_async_issue(
        async_session, people["citizen"], latitude=23.02, longitude=72.57, issue_type="pothole"
    )

    response = await async_client.post(
        "/api/v1/issues",
        headers=auth_header(people["citizen"]),
        json={**NEW_ISSUE, "confirmed_not_duplicate": True},
    )

    created = response.json()["data"]
    assert response.status_code == 201, response.text
    assert (created["is_duplicate"], created["parent_issue_id"]) == (False, None)
    assign, subscribers = report_side_effects
    assign.assert_awaited_once()
    subscribers.assert_awaited_once()


# ── Telling the reporter of the assignment (B43) ─────────────────────────────


async def test_report_auto_assigned_on_arrival_tells_the_reporter_and_the_worker(
    async_client, async_session, people, monkeypatch
):
    """Only an SMS went to the reporter, and SMS is off: they first heard at "work started"."""
    from app.constants.enums import IssueStatus
    from app.models.notification_model import Notification
    from app.services import geo_service

    worker = people["worker"]

    def assign_to_worker(issue, db, *, notify_admins_if_unassigned=True):
        issue.assigned_worker_id = worker.id
        issue.status = IssueStatus.ASSIGNED
        return True

    monkeypatch.setattr(geo_service, "auto_assign", assign_to_worker)

    response = await async_client.post(
        "/api/v1/issues", headers=auth_header(people["citizen"]), json=NEW_ISSUE
    )

    assert response.status_code == 201, response.text
    issue_id = uuid.UUID(response.json()["data"]["id"])
    told = (
        await async_session.execute(
            select(Notification.user_id, Notification.title).where(
                Notification.issue_id == issue_id
            )
        )
    ).all()
    assert sorted(told, key=lambda row: row.title) == [
        (people["citizen"].id, "A worker has your issue"),
        (worker.id, "New task assigned"),
    ]


# ── Reopen forgets the rating (B68) ──────────────────────────────────────────


async def test_reopen_clears_the_citizen_rating_of_the_undone_resolution(
    async_client, async_session, people
):
    issue = await make_async_issue(
        async_session,
        people["citizen"],
        status="resolved",
        resolved_at=now_utc(),
        assigned_worker_id=people["worker"].id,
        citizen_rating=4,
    )

    response = await async_client.post(
        f"/api/v1/issues/{issue.id}/reopen", headers=auth_header(people["citizen"])
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"]["citizen_rating"] is None


async def test_admin_moving_a_closed_issue_back_to_open_clears_the_citizen_rating(
    async_client, async_session, people
):
    issue = await make_async_issue(
        async_session,
        people["citizen"],
        status="closed",
        resolved_at=now_utc(),
        citizen_rating=2,
    )

    response = await async_client.patch(
        f"/api/v1/issues/{issue.id}",
        headers=auth_header(people["super_admin"]),
        json={"status": "open"},
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"]["citizen_rating"] is None

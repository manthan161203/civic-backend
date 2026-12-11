"""Workers as an admin manages them, on /api/v1/admin/workers and the legacy paths.

Before this:
- an edit that set is_active false left the worker signed in, with pushes still arriving;
- a duplicate phone or email in a race answered 500;
- the profile counted only "resolved" tasks, and deleted issues, as finished work;
- the location map showed an unnamed worker by phone number.

Ported from the sync tests in test_worker_pending_invite.py, test_admin_worker_report.py,
test_worker_assignment_scope.py and test_auth_tokens.py, which the moved routes no longer read.
"""

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.constants.enums import UserRole
from app.core.time import now_utc
from app.models.refresh_token_model import RefreshToken
from app.models.user_model import User
from app.services.token_service import issue_token_pair
from tests.conftest import auth_header
from tests.support.async_db import make_async_issue, make_async_user

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def admins(async_session, async_hierarchy):
    return dict(
        ward_admin=await make_async_user(
            async_session, UserRole.WARD_ADMIN, ward_id=async_hierarchy["ward"].id
        ),
        taluka_admin=await make_async_user(
            async_session, UserRole.TALUKA_ADMIN, taluka_id=async_hierarchy["taluka"].id
        ),
        super_admin=await make_async_user(async_session, UserRole.ADMIN),
    )


async def _worker(async_session, ward, **fields):
    return await make_async_user(async_session, UserRole.WORKER, ward_id=ward.id, **fields)


async def _row(async_session, user_id):
    return await async_session.scalar(
        select(User).where(User.id == user_id).execution_options(populate_existing=True)
    )


async def _names(async_client, admin, path="/api/v1/admin/workers", **params):
    response = await async_client.get(path, params=params, headers=auth_header(admin))
    assert response.status_code == 200, response.text
    body = response.json()
    items = body["data"]["items"] if "data" in body else body["items"]
    return {item["name"] for item in items}


# ── The list ──────────────────────────────────────────────────────────────────


async def test_worker_list_separates_invited_signed_in_and_deactivated(
    async_client, async_session, async_hierarchy, admins
):
    ward = async_hierarchy["ward"]
    # An invited worker is inactive until the first sign-in (create_worker).
    await _worker(
        async_session,
        ward,
        name="Never Signed In",
        must_change_password=True,
        invitation_sent_at=now_utc(),
        is_active=False,
    )
    await _worker(async_session, ward, name="Signed In")
    await _worker(async_session, ward, name="Deactivated", is_active=False)
    await _worker(
        async_session, ward, name="Deactivated Invite", is_active=False, must_change_password=True
    )
    await _worker(
        async_session,
        async_hierarchy["other_ward"],
        name="Theirs",
        must_change_password=True,
        invitation_sent_at=now_utc(),
        is_active=False,
    )
    admin = admins["ward_admin"]

    assert await _names(async_client, admin, pending_invite=True) == {"Never Signed In"}
    assert await _names(async_client, admin, pending_invite=False) == {"Signed In"}
    assert await _names(async_client, admin) == {"Signed In"}
    assert await _names(async_client, admin, "/api/v1/admin/workers", is_active=False) == {
        "Deactivated",
        "Deactivated Invite",
    }


# ── Creating and editing ──────────────────────────────────────────────────────


async def test_created_worker_is_listed_as_pending_with_ward_name_when_invited(
    async_client, async_session, async_hierarchy, admins
):
    """An invited worker was in no list but "Deactivated", with a blank ward name."""
    admin = admins["ward_admin"]
    response = await async_client.post(
        "/api/v1/admin/workers",
        headers=auth_header(admin),
        json={"phone": "+919812300021", "email": "invited@example.com", "name": "Invited"},
    )
    assert response.status_code == 201, response.text

    assert response.json()["data"]["user"]["ward"] == async_hierarchy["ward"].name
    assert await _names(async_client, admin, pending_invite=True) == {"Invited"}
    assert "Invited" not in await _names(async_client, admin, is_active=False)


async def test_updating_a_worker_ward_id_sets_the_ward_name_when_moved(
    async_client, async_session, async_hierarchy, admins
):
    worker = await make_async_user(
        async_session, UserRole.WORKER, ward_id=async_hierarchy["ward"].id, ward="Old text"
    )
    other_ward = async_hierarchy["other_ward"]

    response = await async_client.patch(
        f"/api/v1/admin/workers/{worker.id}",
        headers=auth_header(admins["super_admin"]),
        json={"ward_id": str(other_ward.id)},
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"]["ward"] == other_ward.name


async def test_creating_a_worker_returns_the_password_when_no_email_is_sent(
    async_client, async_session, async_hierarchy, admins
):
    response = await async_client.post(
        "/api/v1/admin/workers",
        headers=auth_header(admins["ward_admin"]),
        json={"phone": "+919812300011", "email": "new.worker@example.com", "name": "New"},
    )

    assert response.status_code == 201, response.text
    invitation = response.json()["data"]
    assert invitation["invitation_email_sent"] is False
    assert invitation["temp_password"]
    assert invitation["user"]["ward_id"] == str(async_hierarchy["ward"].id)
    assert invitation["user"]["district_id"] == str(async_hierarchy["district"].id)


async def test_creating_a_worker_with_a_taken_phone_returns_409(
    async_client, async_session, async_hierarchy, admins
):
    existing = await _worker(async_session, async_hierarchy["ward"])

    response = await async_client.post(
        "/api/v1/admin/workers",
        headers=auth_header(admins["super_admin"]),
        json={"phone": existing.phone, "email": "someone.else@example.com"},
    )

    assert response.status_code == 409


async def test_a_taluka_admin_cannot_place_a_worker_in_another_taluka(
    async_client, async_session, async_hierarchy, admins
):
    worker = await _worker(async_session, async_hierarchy["ward"])
    headers = auth_header(admins["taluka_admin"])
    outside = str(async_hierarchy["other_ward"].id)

    created = await async_client.post(
        "/api/v1/admin/workers",
        headers=headers,
        json={"phone": "+919812300001", "email": "outside@example.com", "ward_id": outside},
    )
    moved = await async_client.patch(
        f"/api/v1/admin/workers/{worker.id}", headers=headers, json={"ward_id": outside}
    )

    assert created.status_code == 403, created.text
    assert moved.status_code == 403, moved.text


# ── Deactivating ──────────────────────────────────────────────────────────────


async def test_deactivating_retires_the_invitation_and_every_session(
    async_client, async_session, async_hierarchy, admins
):
    worker = await _worker(
        async_session,
        async_hierarchy["ward"],
        must_change_password=True,
        invitation_sent_at=now_utc(),
        fcm_token="worker-phone",
    )
    issue_token_pair(async_session, worker.id)
    await async_session.flush()

    response = await async_client.post(
        f"/api/v1/admin/workers/{worker.id}/deactivate", headers=auth_header(admins["super_admin"])
    )

    assert response.status_code == 200, response.text
    row = await _row(async_session, worker.id)
    assert (row.is_active, row.must_change_password, row.invitation_sent_at) == (False, False, None)
    assert row.tokens_valid_from is not None and row.fcm_token is None


async def test_an_edit_that_deactivates_ends_the_sessions_too(
    async_client, async_session, async_hierarchy, admins
):
    worker = await _worker(async_session, async_hierarchy["ward"], fcm_token="worker-phone")
    issue_token_pair(async_session, worker.id)
    await async_session.flush()

    response = await async_client.patch(
        f"/api/v1/admin/workers/{worker.id}",
        headers=auth_header(admins["ward_admin"]),
        json={"is_active": False},
    )

    assert response.status_code == 200, response.text
    row = await _row(async_session, worker.id)
    assert row.is_active is False and row.fcm_token is None
    revoked = await async_session.scalars(
        select(RefreshToken.is_revoked).where(RefreshToken.user_id == worker.id)
    )
    assert set(revoked.all()) == {True}


# ── Profile, map and report ───────────────────────────────────────────────────


async def test_profile_and_report_count_finished_live_work(
    async_client, async_session, async_hierarchy, admins
):
    worker = await _worker(async_session, async_hierarchy["ward"], name=None)
    reporter = await make_async_user(async_session)
    # Two closed and one deleted: counting "resolved" only and counting deleted issues gave 1.
    for status, is_deleted in (("closed", False), ("closed", False), ("resolved", True)):
        await make_async_issue(
            async_session,
            reporter,
            assigned_worker_id=worker.id,
            status=status,
            resolved_at=now_utc(),
            is_deleted=is_deleted,
        )
    headers = auth_header(admins["super_admin"])

    profile = await async_client.get(f"/api/v1/admin/workers/{worker.id}", headers=headers)
    report = await async_client.get(f"/api/v1/admin/workers/{worker.id}/report", headers=headers)

    assert profile.json()["data"]["stats"]["tasks_resolved"] == 2
    body = report.json()["data"]
    assert (body["total_assigned"], body["resolved"], body["name"]) == (2, 2, "Assigned worker")
    assert sum(day["resolved"] for day in body["daily_resolved"]) == 2


async def test_worker_report_counts_rejections_when_the_task_went_to_someone_else(
    async_client, async_session, async_hierarchy, admins
):
    """reject_task clears assigned_worker_id, so the report always said Rejected 0."""
    worker = await _worker(async_session, async_hierarchy["ward"])
    other = await _worker(async_session, async_hierarchy["ward"])
    reporter = await make_async_user(async_session)
    await make_async_issue(async_session, reporter, rejected_by_ids=[str(worker.id)])
    await make_async_issue(
        async_session, reporter, assigned_worker_id=other.id, rejected_by_ids=[str(worker.id)]
    )
    await make_async_issue(async_session, reporter, rejected_by_ids=[str(other.id)])
    await make_async_issue(
        async_session, reporter, rejected_by_ids=[str(worker.id)], is_deleted=True
    )

    report = await async_client.get(
        f"/api/v1/admin/workers/{worker.id}/report", headers=auth_header(admins["super_admin"])
    )

    assert report.status_code == 200, report.text
    assert report.json()["data"]["rejected_count"] == 2


async def test_the_map_never_shows_a_phone_for_an_unnamed_worker(
    async_client, async_session, async_hierarchy, admins
):
    worker = await _worker(
        async_session,
        async_hierarchy["ward"],
        name=None,
        is_online=True,
        latitude=22.3,
        longitude=71.2,
    )

    response = await async_client.get(
        "/api/v1/admin/workers/locations", headers=auth_header(admins["ward_admin"])
    )

    assert [item["name"] for item in response.json()["data"]] == ["Assigned worker"]
    assert worker.phone not in response.text


async def test_a_worker_outside_the_area_is_not_found(
    async_client, async_session, async_hierarchy, admins
):
    outsider = await _worker(async_session, async_hierarchy["other_ward"])

    response = await async_client.get(
        f"/api/v1/admin/workers/{outsider.id}", headers=auth_header(admins["ward_admin"])
    )

    assert response.status_code == 404


# ── Suggestions ───────────────────────────────────────────────────────────────


async def test_suggestions_rank_available_near_light_workers_and_skip_refusers(
    async_client, async_session, async_hierarchy, admins
):
    ward = async_hierarchy["ward"]
    near = await _worker(
        async_session, ward, name="Near", is_online=True, latitude=22.301, longitude=71.201
    )
    far = await _worker(
        async_session, ward, name="Far", is_online=True, latitude=22.5, longitude=71.5
    )
    offline = await _worker(async_session, ward, name="Offline", latitude=22.3, longitude=71.2)
    refuser = await _worker(
        async_session, ward, name="Refuser", is_online=True, latitude=22.3, longitude=71.2
    )
    await _worker(async_session, async_hierarchy["other_ward"], name="Elsewhere", is_online=True)
    reporter = await make_async_user(async_session)
    issue = await make_async_issue(
        async_session, reporter, ward_id=ward.id, rejected_by_ids=[str(refuser.id)]
    )

    response = await async_client.get(
        f"/api/v1/admin/issues/{issue.id}/worker-suggestions",
        headers=auth_header(admins["ward_admin"]),
    )

    suggestions = response.json()["data"]["suggestions"]
    assert response.status_code == 200, response.text
    assert [item["worker_id"] for item in suggestions] == [
        str(near.id),
        str(far.id),
        str(offline.id),
    ]
    assert "online" in suggestions[0]["reasons"] and "0 open tasks" in suggestions[0]["reasons"]


async def test_suggestions_for_a_finished_issue_return_400(
    async_client, async_session, async_hierarchy, admins
):
    reporter = await make_async_user(async_session)
    issue = await make_async_issue(
        async_session, reporter, ward_id=async_hierarchy["ward"].id, status="closed"
    )

    response = await async_client.get(
        f"/api/v1/admin/issues/{issue.id}/worker-suggestions",
        headers=auth_header(admins["ward_admin"]),
    )

    assert response.status_code == 400

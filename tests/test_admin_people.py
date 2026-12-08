"""Citizens, admin accounts, role changes and user deletion, on /api/v1/admin and the legacy paths.

Before this:
- deactivating a citizen left them signed in, with pushes still arriving;
- creating a sub-admin checked no place: a district admin could make a taluka admin for a
  taluka in another district;
- deleting a user compared the user's own district or taluka column, so a district admin
  could not delete a worker recorded only by ward;
- a worker whose role was changed kept their open tasks;
- a citizen's "resolved" count skipped closed issues and counted deleted ones.

Three cases are ported from the sync tests in test_authz.py.
"""

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.constants.enums import UserRole
from app.core.time import now_utc
from app.models.issue_model import Issue
from app.models.user_model import User
from app.services.token_service import issue_token_pair
from tests.conftest import auth_header
from tests.support.async_db import make_async_issue, make_async_user

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def place(async_hierarchy):
    return async_hierarchy


@pytest_asyncio.fixture
async def admins(async_session, place):
    return dict(
        ward_admin=await make_async_user(
            async_session, UserRole.WARD_ADMIN, ward_id=place["ward"].id
        ),
        taluka_admin=await make_async_user(
            async_session,
            UserRole.TALUKA_ADMIN,
            taluka_id=place["taluka"].id,
            district_id=place["district"].id,
        ),
        district_admin=await make_async_user(
            async_session, UserRole.DISTRICT_ADMIN, district_id=place["district"].id
        ),
        super_admin=await make_async_user(async_session, UserRole.ADMIN),
    )


async def _row(async_session, user_id):
    return await async_session.scalar(
        select(User).where(User.id == user_id).execution_options(populate_existing=True)
    )


# ── Citizens ──────────────────────────────────────────────────────────────────


async def test_citizen_list_is_scoped_and_counts_live_reports(
    async_client, async_session, place, admins
):
    mine = await make_async_user(async_session, ward_id=place["ward"].id, name="Mine")
    await make_async_user(async_session, ward_id=place["other_ward"].id, name="Theirs")
    await make_async_issue(async_session, mine)
    await make_async_issue(async_session, mine, is_deleted=True)

    response = await async_client.get(
        "/api/v1/admin/citizens", headers=auth_header(admins["ward_admin"])
    )

    items = response.json()["data"]["items"]
    assert [(item["name"], item["total_issues_reported"]) for item in items] == [("Mine", 1)]


async def test_citizen_profile_counts_closed_as_resolved(
    async_client, async_session, place, admins
):
    citizen = await make_async_user(async_session, ward_id=place["ward"].id)
    for _ in range(2):
        await make_async_issue(async_session, citizen, status="closed", resolved_at=now_utc())
    await make_async_issue(async_session, citizen, status="resolved", is_deleted=True)
    await make_async_issue(async_session, citizen)

    response = await async_client.get(
        f"/api/v1/admin/citizens/{citizen.id}", headers=auth_header(admins["ward_admin"])
    )

    assert response.json()["data"]["stats"] == {
        "total_reported": 3,
        "total_resolved": 2,
        "total_open": 1,
    }


async def test_deactivating_a_citizen_ends_their_sessions(
    async_client, async_session, place, admins
):
    citizen = await make_async_user(
        async_session, ward_id=place["ward"].id, fcm_token="citizen-phone"
    )
    issue_token_pair(async_session, citizen.id)
    await async_session.flush()

    response = await async_client.post(
        f"/api/v1/admin/citizens/{citizen.id}/deactivate", headers=auth_header(admins["ward_admin"])
    )

    assert response.json()["data"] == {"id": str(citizen.id), "is_active": False}
    row = await _row(async_session, citizen.id)
    assert row.fcm_token is None and row.tokens_valid_from is not None


# ── Sub-admins ────────────────────────────────────────────────────────────────


async def test_a_district_admin_cannot_create_a_taluka_admin_elsewhere(
    async_client, async_session, place, admins
):
    response = await async_client.post(
        "/api/v1/admin/admins",
        headers=auth_header(admins["district_admin"]),
        json={
            "phone": "+919812300021",
            "name": "Elsewhere",
            "role": "taluka_admin",
            "taluka_id": str(place["other_taluka"].id),
        },
    )

    assert response.status_code == 403, response.text


async def test_a_new_ward_admin_needs_a_ward_and_gets_its_taluka_and_district(
    async_client, async_session, place, admins
):
    headers = auth_header(admins["taluka_admin"])

    missing = await async_client.post(
        "/api/v1/admin/admins",
        headers=headers,
        json={"phone": "+919812300022", "name": "No Ward", "role": "ward_admin"},
    )
    created = await async_client.post(
        "/api/v1/admin/admins",
        headers=headers,
        json={
            "phone": "+919812300023",
            "name": "Ward One",
            "role": "ward_admin",
            "ward_id": str(place["ward"].id),
        },
    )

    assert missing.status_code == 422
    assert created.status_code == 201, created.text
    user = created.json()["data"]
    assert (user["taluka_id"], user["district_id"]) == (
        str(place["taluka"].id),
        str(place["district"].id),
    )


async def test_an_admin_cannot_edit_their_own_record_or_move_a_subordinate_outside(
    async_client, async_session, place, admins
):
    subordinate = await make_async_user(
        async_session, UserRole.WARD_ADMIN, ward_id=place["ward"].id, taluka_id=place["taluka"].id
    )
    headers = auth_header(admins["taluka_admin"])

    own = await async_client.patch(
        f"/api/v1/admin/admins/{admins['taluka_admin'].id}",
        headers=headers,
        json={"taluka_id": str(place["other_taluka"].id)},
    )
    outside = await async_client.patch(
        f"/api/v1/admin/admins/{subordinate.id}",
        headers=headers,
        json={"ward_id": str(place["other_ward"].id)},
    )

    assert own.status_code == 403
    assert outside.status_code == 403
    assert (await _row(async_session, subordinate.id)).ward_id == place["ward"].id


# ── Deleting and roles ────────────────────────────────────────────────────────


async def test_a_district_admin_deletes_a_worker_recorded_only_by_ward(
    async_client, async_session, place, admins
):
    worker = await make_async_user(
        async_session, UserRole.WORKER, ward_id=place["ward"].id, fcm_token="worker-phone"
    )
    reporter = await make_async_user(async_session)
    task = await make_async_issue(
        async_session, reporter, assigned_worker_id=worker.id, status="in_progress"
    )

    response = await async_client.delete(
        f"/api/v1/admin/users/{worker.id}", headers=auth_header(admins["district_admin"])
    )

    assert response.status_code == 204, response.text
    row = await _row(async_session, worker.id)
    assert row.is_active is False and row.fcm_token is None
    issue = await async_session.scalar(
        select(Issue).where(Issue.id == task.id).execution_options(populate_existing=True)
    )
    assert (issue.status, issue.assigned_worker_id) == ("open", None)


async def test_a_ward_admin_cannot_delete_a_user_with_no_place(async_client, async_session, admins):
    unplaced = await make_async_user(async_session, UserRole.WORKER)

    response = await async_client.delete(
        f"/api/v1/admin/users/{unplaced.id}", headers=auth_header(admins["ward_admin"])
    )

    assert response.status_code == 403
    assert (await _row(async_session, unplaced.id)).is_active is True


async def test_a_ward_admin_cannot_delete_a_citizen(async_client, async_session, place, admins):
    citizen = await make_async_user(async_session, ward_id=place["ward"].id)

    response = await async_client.delete(
        f"/api/v1/admin/users/{citizen.id}", headers=auth_header(admins["ward_admin"])
    )

    assert response.status_code == 403


async def test_changing_a_workers_role_reopens_their_tasks(async_client, async_session, admins):
    worker = await make_async_user(async_session, UserRole.WORKER)
    reporter = await make_async_user(async_session)
    task = await make_async_issue(
        async_session, reporter, assigned_worker_id=worker.id, status="assigned"
    )

    response = await async_client.patch(
        f"/api/v1/admin/users/{worker.id}/role",
        json={"role": "citizen"},
        headers=auth_header(admins["super_admin"]),
    )

    assert response.status_code == 200, response.text
    issue = await async_session.scalar(
        select(Issue).where(Issue.id == task.id).execution_options(populate_existing=True)
    )
    assert issue.status == "open"


async def test_only_the_super_admin_changes_roles(async_client, async_session, admins):
    citizen = await make_async_user(async_session)

    response = await async_client.patch(
        f"/api/v1/admin/users/{citizen.id}/role",
        headers=auth_header(admins["district_admin"]),
        json={"role": "worker"},
    )

    assert response.status_code == 403

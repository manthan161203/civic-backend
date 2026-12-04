"""A worker is assigned, routed and created only inside the right area.

Before this, assigning a worker checked only the role and `is_active`; auto-assign
picked the nearest online worker in the whole state and ignored the workers who had
rejected the issue; a worker could rename their own ward, which drives routing; and a
taluka admin could create or move a worker into another taluka through `ward_id`.
Workers often have only a ward recorded, so a district admin could not even see them.
"""

import uuid

import pytest
from sqlalchemy import select

from app.constants.enums import UserRole
from app.core.deps import user_scope_filter
from app.models.issue_model import Issue
from app.models.user_model import User
from app.services.geo_service import auto_assign
from tests.conftest import auth_header, make_user
from tests.support.async_db import make_async_issue, make_async_user

pytest_plugins = ["tests.support.async_db"]


def _online_worker(db, ward, latitude, longitude, **fields):
    return make_user(
        db,
        "worker",
        ward_id=ward.id,
        is_online=True,
        is_available=True,
        latitude=latitude,
        longitude=longitude,
        **fields,
    )


def _issue_in(db, ward, reporter, **fields):
    issue = Issue(
        id=uuid.uuid4(),
        reporter_id=reporter.id,
        issue_type="pothole",
        description="pothole",
        latitude=22.30,
        longitude=70.80,
        ward_id=ward.id,
        status="open",
        priority="medium",
        severity="medium",
        before_photos=[],
        after_photos=[],
        **fields,
    )
    db.add(issue)
    db.flush()
    return issue


def test_district_admin_sees_a_worker_who_has_only_a_ward(db, hierarchy):
    district_admin = make_user(db, "district_admin", district_id=hierarchy["district"].id)
    ward_only_worker = make_user(db, "worker", ward_id=hierarchy["ward"].id)

    found = db.scalar(
        select(User).where(User.id == ward_only_worker.id, *user_scope_filter(district_admin))
    )

    assert found is not None


def test_auto_assign_never_picks_a_worker_outside_the_issues_district(db, hierarchy, citizen):
    # The nearest worker stands on the issue but works in another district.
    outsider = _online_worker(db, hierarchy["other_ward"], 22.30, 70.80)
    insider = _online_worker(db, hierarchy["ward"], 22.33, 70.83)
    issue = _issue_in(db, hierarchy["ward"], citizen)

    assert auto_assign(issue, db) is True

    assert issue.assigned_worker_id == insider.id
    assert issue.assigned_worker_id != outsider.id


def test_auto_assign_skips_workers_who_rejected_the_issue(db, hierarchy, citizen):
    rejecter = _online_worker(db, hierarchy["ward"], 22.30, 70.80)
    other = _online_worker(db, hierarchy["ward"], 22.33, 70.83)
    issue = _issue_in(db, hierarchy["ward"], citizen, rejected_by_ids=[str(rejecter.id)])

    assert auto_assign(issue, db) is True

    assert issue.assigned_worker_id == other.id


def test_taluka_admin_cannot_create_a_worker_in_another_taluka(client, hierarchy, taluka_admin):
    response = client.post(
        "/admin/workers",
        headers=auth_header(taluka_admin),
        json={
            "phone": "+919812300001",
            "email": "outside.worker@example.com",
            "name": "Outside Worker",
            "ward_id": str(hierarchy["other_ward"].id),
        },
    )

    assert response.status_code == 403, response.text


def test_taluka_admin_cannot_move_a_worker_into_another_taluka(client, db, hierarchy, taluka_admin):
    worker = make_user(
        db,
        "worker",
        ward_id=hierarchy["ward"].id,
        taluka_id=hierarchy["taluka"].id,
        district_id=hierarchy["district"].id,
    )

    response = client.put(
        f"/admin/workers/{worker.id}",
        headers=auth_header(taluka_admin),
        json={"ward_id": str(hierarchy["other_ward"].id)},
    )

    assert response.status_code == 403, response.text


@pytest.mark.asyncio
async def test_ward_admin_cannot_assign_a_worker_from_another_ward(
    async_client, async_session, async_hierarchy
):
    ward_admin = await make_async_user(
        async_session, UserRole.WARD_ADMIN, ward_id=async_hierarchy["ward"].id
    )
    outside_worker = await make_async_user(
        async_session, UserRole.WORKER, ward_id=async_hierarchy["other_ward"].id
    )
    reporter = await make_async_user(async_session)
    issue = await make_async_issue(async_session, reporter, ward_id=async_hierarchy["ward"].id)

    response = await async_client.patch(
        f"/api/v1/issues/{issue.id}",
        headers=auth_header(ward_admin),
        json={"assigned_worker_id": str(outside_worker.id)},
    )

    assert response.status_code == 403, response.text


@pytest.mark.asyncio
async def test_ward_admin_can_assign_a_worker_from_their_ward(
    async_client, async_session, async_hierarchy
):
    ward_admin = await make_async_user(
        async_session, UserRole.WARD_ADMIN, ward_id=async_hierarchy["ward"].id
    )
    own_worker = await make_async_user(
        async_session, UserRole.WORKER, ward_id=async_hierarchy["ward"].id
    )
    reporter = await make_async_user(async_session)
    issue = await make_async_issue(async_session, reporter, ward_id=async_hierarchy["ward"].id)

    response = await async_client.patch(
        f"/api/v1/issues/{issue.id}",
        headers=auth_header(ward_admin),
        json={"assigned_worker_id": str(own_worker.id)},
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"]["assigned_worker_id"] == str(own_worker.id)


@pytest.mark.asyncio
async def test_worker_cannot_rename_their_own_ward(async_client, async_session):
    worker = await make_async_user(async_session, UserRole.WORKER, ward="Ward 3")
    citizen = await make_async_user(async_session)

    worker_edit = await async_client.patch(
        "/api/v1/me", headers=auth_header(worker), json={"ward": "Ward 9"}
    )
    citizen_edit = await async_client.patch(
        "/api/v1/me", headers=auth_header(citizen), json={"ward": "Ward 9"}
    )

    assert worker_edit.status_code == 403, worker_edit.text
    assert citizen_edit.status_code == 200, citizen_edit.text

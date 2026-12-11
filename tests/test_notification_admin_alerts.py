"""Admin alerts reach every admin over the issue's ward, in the inbox at /me/notifications (B26).

The console had no inbox, so the alerts written for admins went unseen; it now reads
/me/notifications. Three alerts were written only for the super admins: an issue that needs a
worker by hand, an SOS, and a reopened issue. The ward, taluka and district admins who act on
them never had them. (Escalations, blocked tasks, disputes, complaints and a failed AI check
already reached the admins over the ward.)
"""

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.constants.enums import UserRole
from app.models.notification_model import Notification
from tests.conftest import auth_header
from tests.support.async_db import make_async_issue, make_async_user

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio

NEEDS_A_WORKER = "Issue needs a worker"


@pytest_asyncio.fixture
async def admins(async_session, async_hierarchy):
    place = async_hierarchy
    return dict(
        ward_admin=await make_async_user(
            async_session, UserRole.WARD_ADMIN, ward_id=place["ward"].id
        ),
        taluka_admin=await make_async_user(
            async_session, UserRole.TALUKA_ADMIN, taluka_id=place["taluka"].id
        ),
        district_admin=await make_async_user(
            async_session, UserRole.DISTRICT_ADMIN, district_id=place["district"].id
        ),
        super_admin=await make_async_user(async_session, UserRole.ADMIN),
        other_ward_admin=await make_async_user(
            async_session, UserRole.WARD_ADMIN, ward_id=place["other_ward"].id
        ),
    )


async def _inbox_titles(async_client, admin) -> list[str]:
    response = await async_client.get("/api/v1/me/notifications", headers=auth_header(admin))
    assert response.status_code == 200, response.text
    return [item["title"] for item in response.json()["data"]["items"]]


@pytest.mark.parametrize("role", ["ward_admin", "taluka_admin", "district_admin", "super_admin"])
async def test_admin_inbox_lists_counts_and_marks_read_for_every_admin_role(
    async_client, async_session, admins, role
):
    admin = admins[role]
    first = Notification(user_id=admin.id, title="One", body="b", type="system")
    second = Notification(user_id=admin.id, title="Two", body="b", type="system")
    async_session.add_all([first, second])
    await async_session.flush()
    headers = auth_header(admin)

    listed = await async_client.get("/api/v1/me/notifications", headers=headers)
    read_one = await async_client.post(f"/api/v1/me/notifications/{first.id}/read", headers=headers)
    count_after_one = await async_client.get("/api/v1/me/notifications/count", headers=headers)
    read_all = await async_client.post("/api/v1/me/notifications/read-all", headers=headers)
    count_after_all = await async_client.get("/api/v1/me/notifications/count", headers=headers)

    assert listed.status_code == 200, listed.text
    assert {item["title"] for item in listed.json()["data"]["items"]} == {"One", "Two"}
    assert read_one.status_code == 204
    assert count_after_one.json()["data"]["unread"] == 1
    assert read_all.json()["data"]["count"] == 1
    assert count_after_all.json()["data"]["unread"] == 0


async def test_sos_report_with_no_worker_alerts_every_admin_over_the_ward(
    async_client, async_session, admins, async_hierarchy
):
    citizen = await make_async_user(async_session)

    response = await async_client.post(
        "/api/v1/issues",
        headers=auth_header(citizen),
        json={
            "issue_type": "pothole",
            "description": "a sinkhole opened in the road",
            "latitude": 23.02,
            "longitude": 72.57,
            "ward_id": str(async_hierarchy["ward"].id),
            "is_sos": True,
        },
    )

    assert response.status_code == 201, response.text
    for role in ("ward_admin", "taluka_admin", "district_admin", "super_admin"):
        titles = await _inbox_titles(async_client, admins[role])
        assert NEEDS_A_WORKER in titles, role
        assert any("SOS" in title for title in titles), role
    assert await _inbox_titles(async_client, admins["other_ward_admin"]) == []


async def test_reopened_issue_alerts_the_admins_over_its_ward(
    async_client, async_session, admins, async_hierarchy
):
    reporter = await make_async_user(async_session)
    issue = await make_async_issue(
        async_session, reporter, status="resolved", ward_id=async_hierarchy["ward"].id
    )

    response = await async_client.post(
        f"/api/v1/issues/{issue.id}/reopen", headers=auth_header(reporter)
    )

    assert response.status_code == 200, response.text
    alerted = await async_session.scalars(
        select(Notification.user_id).where(
            Notification.issue_id == issue.id, Notification.title == "Issue reopened"
        )
    )
    assert set(alerted) == {
        admins[role].id for role in ("ward_admin", "taluka_admin", "district_admin", "super_admin")
    }

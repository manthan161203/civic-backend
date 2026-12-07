"""Complaints about workers on /api/v1 and the legacy paths.

Before this, anyone could complain about any worker in the state, with no issue named and
any number of times; every admin in the state was alerted; any admin could read any
worker's complaint counts, which counted complaints under investigation as dismissed;
photos uploaded on the event loop with no limit; a decided complaint could be decided
again; and an unknown status filter on the admin list answered 500.
"""

from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from app.constants.enums import UserRole
from app.models.worker_complaint_model import WorkerComplaint
from app.services import issue_command_service
from tests.conftest import auth_header
from tests.support.async_db import make_async_issue, make_async_user

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio

DESCRIPTION = "The worker left the trench open overnight."
PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00"
    b"\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00"
    b"\x00\x00\x00IEND\xaeB`\x82"
)


@pytest.fixture
def notify(monkeypatch):
    captured = AsyncMock()
    monkeypatch.setattr(issue_command_service, "notify_about_issue", captured)
    return captured


@pytest_asyncio.fixture
async def setting(async_session, async_hierarchy):
    """A worker in the test ward, an issue of theirs, its reporter, and admins here and away."""
    ward = async_hierarchy["ward"]
    worker = await make_async_user(async_session, UserRole.WORKER, ward_id=ward.id, name="Ravi")
    reporter = await make_async_user(async_session)
    issue = await make_async_issue(
        async_session, reporter, status="resolved", assigned_worker_id=worker.id, ward_id=ward.id
    )
    admin_here = await make_async_user(async_session, UserRole.WARD_ADMIN, ward_id=ward.id)
    admin_away = await make_async_user(
        async_session, UserRole.WARD_ADMIN, ward_id=async_hierarchy["other_ward"].id
    )
    return dict(
        worker=worker, reporter=reporter, issue=issue, admin_here=admin_here, admin_away=admin_away
    )


async def _complaint(async_session, setting, **fields):
    defaults = dict(
        worker_id=setting["worker"].id,
        citizen_id=setting["reporter"].id,
        issue_id=setting["issue"].id,
        reason="poor_work",
        description=DESCRIPTION,
        photos=[],
        status="pending",
    )
    defaults.update(fields)
    complaint = WorkerComplaint(**defaults)
    async_session.add(complaint)
    await async_session.flush()
    return complaint


def _body(setting, **fields):
    return {
        "issue_id": str(setting["issue"].id),
        "reason": "poor_work",
        "description": DESCRIPTION,
        **fields,
    }


# ── Filing ────────────────────────────────────────────────────────────────────


async def test_the_reporter_complains_about_their_issues_worker(async_client, setting, notify):
    response = await async_client.post(
        "/api/v1/worker-complaints", headers=auth_header(setting["reporter"]), json=_body(setting)
    )

    assert response.status_code == 201, response.text
    complaint = response.json()["data"]
    assert complaint["worker_id"] == str(setting["worker"].id)
    assert complaint["status"] == "pending"


async def test_a_complaint_alerts_only_the_admins_over_the_issue(async_client, setting, notify):
    await async_client.post(
        "/api/v1/worker-complaints", headers=auth_header(setting["reporter"]), json=_body(setting)
    )

    alerted = {call.args[2] for call in notify.await_args_list}
    assert setting["admin_here"].id in alerted
    assert setting["admin_away"].id not in alerted


async def test_complaining_about_someone_elses_issue_returns_403(
    async_client, async_session, setting, notify
):
    stranger = await make_async_user(async_session)

    response = await async_client.post(
        "/workers/complaints",
        headers=auth_header(stranger),
        json={**_body(setting), "worker_id": str(setting["worker"].id)},
    )

    assert response.status_code == 403


async def test_legacy_complaint_without_an_issue_returns_422(async_client, setting, notify):
    response = await async_client.post(
        "/workers/complaints",
        headers=auth_header(setting["reporter"]),
        json={
            "worker_id": str(setting["worker"].id),
            "reason": "poor_work",
            "description": DESCRIPTION,
        },
    )

    assert response.status_code == 422


async def test_legacy_complaint_naming_another_worker_returns_422(
    async_client, async_session, setting, notify
):
    other_worker = await make_async_user(async_session, UserRole.WORKER)

    response = await async_client.post(
        "/workers/complaints",
        headers=auth_header(setting["reporter"]),
        json={**_body(setting), "worker_id": str(other_worker.id)},
    )

    assert response.status_code == 422


async def test_a_second_open_complaint_on_the_issue_returns_409(
    async_client, async_session, setting, notify
):
    await _complaint(async_session, setting)

    response = await async_client.post(
        "/api/v1/worker-complaints", headers=auth_header(setting["reporter"]), json=_body(setting)
    )

    assert response.status_code == 409


async def test_complaint_photos_are_appended_up_to_the_limit(
    async_client, async_session, setting, monkeypatch
):
    monkeypatch.setattr(
        "app.services.storage.upload_image_or_raise",
        lambda *args, **kwargs: "https://img.example/evidence.png",
    )
    monkeypatch.setattr("app.core.config.settings.MAX_PHOTOS_PER_ISSUE", 2)
    complaint = await _complaint(async_session, setting)
    headers = auth_header(setting["reporter"])
    path = f"/api/v1/worker-complaints/{complaint.id}/photos"

    first = await async_client.post(
        path, headers=headers, files=[("photos", ("one.png", PNG, "image/png"))]
    )
    too_many = await async_client.post(
        f"/workers/complaints/{complaint.id}/photos",
        headers=headers,
        files=[("photos", ("a.png", PNG, "image/png")), ("photos", ("b.png", PNG, "image/png"))],
    )

    assert first.status_code == 200, first.text
    assert first.json()["data"]["photos"] == ["https://img.example/evidence.png"]
    assert too_many.status_code == 422


async def test_my_complaints_lists_only_what_i_filed(async_client, async_session, setting):
    mine = await _complaint(async_session, setting)
    other_citizen = await make_async_user(async_session)
    await _complaint(async_session, setting, citizen_id=other_citizen.id)

    response = await async_client.get("/me/complaints", headers=auth_header(setting["reporter"]))

    assert [complaint["id"] for complaint in response.json()] == [str(mine.id)]


# ── Admin ─────────────────────────────────────────────────────────────────────


async def test_admin_complaint_list_is_scoped_and_names_the_worker(
    async_client, async_session, setting
):
    await _complaint(async_session, setting)

    here = await async_client.get(
        "/api/v1/admin/worker-complaints", headers=auth_header(setting["admin_here"])
    )
    legacy = await async_client.get("/admin/complaints", headers=auth_header(setting["admin_here"]))
    away = await async_client.get(
        "/api/v1/admin/worker-complaints", headers=auth_header(setting["admin_away"])
    )

    assert here.status_code == 200, here.text
    assert [item["worker_name"] for item in here.json()["data"]["items"]] == ["Ravi"]
    assert [item["worker_name"] for item in legacy.json()] == ["Ravi"]
    assert away.json()["data"]["total"] == 0


async def test_legacy_admin_complaint_list_returns_422_for_unknown_status(async_client, setting):
    response = await async_client.get(
        "/admin/complaints", params={"status": "closed"}, headers=auth_header(setting["admin_here"])
    )

    assert response.status_code == 422


async def test_a_decided_complaint_cannot_be_decided_again(async_client, async_session, setting):
    complaint = await _complaint(async_session, setting, status="dismissed")

    response = await async_client.patch(
        f"/api/v1/admin/worker-complaints/{complaint.id}",
        headers=auth_header(setting["admin_here"]),
        json={"status": "resolved"},
    )

    assert response.status_code == 409


async def test_an_out_of_scope_admin_cannot_review_a_complaint(
    async_client, async_session, setting
):
    complaint = await _complaint(async_session, setting)

    response = await async_client.post(
        f"/admin/complaints/{complaint.id}/resolve",
        headers=auth_header(setting["admin_away"]),
        json={"status": "resolved"},
    )

    assert response.status_code == 404


async def test_worker_complaint_summary_is_scoped_and_counts_each_status(
    async_client, async_session, setting
):
    await _complaint(async_session, setting, status="investigating")
    await _complaint(async_session, setting, status="dismissed")
    path = f"/admin/workers/{setting['worker'].id}/complaints"

    here = await async_client.get(path, headers=auth_header(setting["admin_here"]))
    away = await async_client.get(path, headers=auth_header(setting["admin_away"]))

    assert here.status_code == 200, here.text
    assert here.json()["total_complaints"] == 2
    assert here.json()["dismissed"] == 1
    assert away.status_code == 404

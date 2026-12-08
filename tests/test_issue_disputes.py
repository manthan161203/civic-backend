"""Disputes on /api/v1 and the legacy paths (B18).

Before this, a dispute reopened any issue without a transition check, alerted every admin in
the state, could be filed twice at once, and the super admin could file one on anyone's
issue; `under_review` was never set; rejecting forced the issue to resolved with no
resolution time.
"""

from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.constants.enums import UserRole
from app.models.dispute_model import Dispute
from app.models.issue_model import Issue
from app.services import dispute_service
from tests.conftest import auth_header
from tests.support.async_db import make_async_issue, make_async_user

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio

REASON = "The pothole is still there after the rain."


@pytest.fixture
def notifications(monkeypatch):
    notify = AsyncMock()
    reassign = AsyncMock()
    monkeypatch.setattr(dispute_service, "notify_about_issue", notify)
    monkeypatch.setattr(dispute_service, "reassign_reopened_issue", reassign)
    return notify, reassign


async def _resolved_issue(async_session, reporter, **fields):
    worker = await make_async_user(async_session, UserRole.WORKER)
    return await make_async_issue(
        async_session, reporter, status="resolved", assigned_worker_id=worker.id, **fields
    )


async def _issue_row(async_session, issue_id):
    return await async_session.scalar(
        select(Issue).where(Issue.id == issue_id).execution_options(populate_existing=True)
    )


async def test_the_reporter_disputes_a_resolved_issue_and_it_reopens(
    async_client, async_session, notifications
):
    reporter = await make_async_user(async_session)
    issue = await _resolved_issue(async_session, reporter)

    response = await async_client.post(
        f"/api/v1/issues/{issue.id}/disputes",
        headers=auth_header(reporter),
        json={"reason": REASON},
    )

    assert response.status_code == 201, response.text
    assert response.json()["data"]["status"] == "open"
    reopened = await _issue_row(async_session, issue.id)
    assert reopened.status == "open"
    assert reopened.resolved_at is None


async def test_only_a_resolved_issue_can_be_disputed(async_client, async_session, notifications):
    reporter = await make_async_user(async_session)
    issue = await make_async_issue(async_session, reporter, status="in_progress")

    response = await async_client.post(
        f"/api/v1/issues/{issue.id}/disputes",
        headers=auth_header(reporter),
        json={"reason": REASON},
    )

    assert response.status_code == 400


async def test_only_the_reporter_disputes_not_even_the_super_admin(
    async_client, async_session, notifications
):
    reporter = await make_async_user(async_session)
    super_admin = await make_async_user(async_session, UserRole.ADMIN)
    issue = await _resolved_issue(async_session, reporter)

    response = await async_client.post(
        f"/api/v1/issues/{issue.id}/disputes",
        headers=auth_header(super_admin),
        json={"reason": REASON},
    )

    assert response.status_code == 403


async def test_a_second_active_dispute_is_a_conflict(async_client, async_session, notifications):
    reporter = await make_async_user(async_session)
    issue = await _resolved_issue(async_session, reporter)
    async_session.add(Dispute(issue_id=issue.id, citizen_id=reporter.id, reason=REASON, photos=[]))
    await async_session.flush()

    response = await async_client.post(
        f"/api/v1/issues/{issue.id}/disputes",
        headers=auth_header(reporter),
        json={"reason": REASON},
    )

    assert response.status_code == 409


async def test_a_dispute_alerts_only_the_admins_over_the_issue(
    async_client, async_session, async_hierarchy, notifications
):
    ward_admin = await make_async_user(
        async_session, UserRole.WARD_ADMIN, ward_id=async_hierarchy["ward"].id
    )
    elsewhere = await make_async_user(
        async_session, UserRole.WARD_ADMIN, ward_id=async_hierarchy["other_ward"].id
    )
    reporter = await make_async_user(async_session)
    issue = await _resolved_issue(async_session, reporter, ward_id=async_hierarchy["ward"].id)

    await async_client.post(
        f"/api/v1/issues/{issue.id}/disputes",
        headers=auth_header(reporter),
        json={"reason": REASON},
    )

    notify, _ = notifications
    alerted = {call.args[2] for call in notify.await_args_list}
    assert ward_admin.id in alerted
    assert elsewhere.id not in alerted


async def test_rejecting_restores_the_resolution_with_its_time(
    async_client, async_session, async_hierarchy, notifications
):
    ward_admin = await make_async_user(
        async_session, UserRole.WARD_ADMIN, ward_id=async_hierarchy["ward"].id
    )
    reporter = await make_async_user(async_session)
    issue = await _resolved_issue(async_session, reporter, ward_id=async_hierarchy["ward"].id)
    filed = await async_client.post(
        f"/api/v1/issues/{issue.id}/disputes",
        headers=auth_header(reporter),
        json={"reason": REASON},
    )
    dispute_id = filed.json()["data"]["id"]

    reviewing = await async_client.patch(
        f"/api/v1/admin/disputes/{dispute_id}",
        headers=auth_header(ward_admin),
        json={"status": "under_review"},
    )
    rejected = await async_client.patch(
        f"/api/v1/admin/disputes/{dispute_id}",
        headers=auth_header(ward_admin),
        json={"status": "rejected", "admin_notes": "Fixed on inspection"},
    )

    assert reviewing.json()["data"]["status"] == "under_review"
    assert rejected.status_code == 200, rejected.text
    restored = await _issue_row(async_session, issue.id)
    assert restored.status == "resolved"
    assert restored.resolved_at is not None
    assert restored.assigned_worker_id is not None


async def test_accepting_frees_the_issue_for_a_new_worker(
    async_client, async_session, notifications
):
    super_admin = await make_async_user(async_session, UserRole.ADMIN)
    reporter = await make_async_user(async_session)
    issue = await _resolved_issue(async_session, reporter)
    filed = await async_client.post(
        f"/api/v1/issues/{issue.id}/disputes",
        headers=auth_header(reporter),
        json={"reason": REASON},
    )

    accepted = await async_client.patch(
        f"/api/v1/admin/disputes/{filed.json()['data']['id']}",
        headers=auth_header(super_admin),
        json={"status": "accepted"},
    )

    assert accepted.status_code == 200, accepted.text
    freed = await _issue_row(async_session, issue.id)
    assert freed.status == "open"
    assert freed.assigned_worker_id is None
    _, reassign = notifications
    reassign.assert_awaited_once()


async def test_an_out_of_scope_admin_cannot_see_or_decide_a_dispute(
    async_client, async_session, async_hierarchy, notifications
):
    elsewhere = await make_async_user(
        async_session, UserRole.WARD_ADMIN, ward_id=async_hierarchy["other_ward"].id
    )
    reporter = await make_async_user(async_session)
    issue = await _resolved_issue(async_session, reporter, ward_id=async_hierarchy["ward"].id)
    filed = await async_client.post(
        f"/api/v1/issues/{issue.id}/disputes",
        headers=auth_header(reporter),
        json={"reason": REASON},
    )

    listed = await async_client.get("/api/v1/admin/disputes", headers=auth_header(elsewhere))
    decided = await async_client.patch(
        f"/api/v1/admin/disputes/{filed.json()['data']['id']}",
        headers=auth_header(elsewhere),
        json={"status": "rejected"},
    )
    read = await async_client.get(
        f"/api/v1/issues/{issue.id}/disputes", headers=auth_header(elsewhere)
    )

    assert listed.json()["data"]["total"] == 0
    assert decided.status_code == 404
    assert read.status_code == 404


async def test_an_unassigned_worker_cannot_read_an_issues_disputes(async_client, async_session):
    reporter = await make_async_user(async_session)
    worker = await make_async_user(async_session, UserRole.WORKER)
    issue = await make_async_issue(async_session, reporter)

    response = await async_client.get(
        f"/api/v1/issues/{issue.id}/disputes", headers=auth_header(worker)
    )

    assert response.status_code == 403


PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00"
    b"\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00"
    b"\x00\x00\x00IEND\xaeB`\x82"
)


async def test_evidence_photos_are_added_to_the_open_dispute(
    async_client, async_session, notifications, monkeypatch
):
    stored = iter(["https://img.example/one.png", "https://img.example/two.png"])
    monkeypatch.setattr(
        "app.integrations.storage.storage_client.upload_image_or_raise",
        lambda *args, **kwargs: next(stored),
    )
    reporter = await make_async_user(async_session)
    issue = await _resolved_issue(async_session, reporter)
    await async_client.post(
        f"/api/v1/issues/{issue.id}/disputes",
        headers=auth_header(reporter),
        json={"reason": REASON},
    )

    first = await async_client.post(
        f"/api/v1/issues/{issue.id}/disputes/photos",
        headers=auth_header(reporter),
        files=[("photos", ("one.png", PNG, "image/png"))],
    )
    second = await async_client.post(
        f"/api/v1/issues/{issue.id}/disputes/photos",
        headers=auth_header(reporter),
        files=[("photos", ("two.png", PNG, "image/png"))],
    )

    assert first.status_code == 200, first.text
    assert second.json()["data"]["photos"] == [
        "https://img.example/one.png",
        "https://img.example/two.png",
    ]

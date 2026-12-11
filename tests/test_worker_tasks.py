"""A worker's tasks on /api/v1/workers/me and the legacy /workers paths.

Before this, the task routes listed and changed deleted issues; escalations, blocked
tasks and poor resolutions alerted only the super admins, never the admins over the
issue's ward; and resolving an issue through PATCH paid no points, while the task
route did (B21).
"""

from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.constants.enums import UserRole
from app.models.issue_comment_model import IssueComment
from app.models.issue_model import Issue
from app.models.reward_model import RewardTransaction
from app.models.user_model import User
from app.services import issue_command_service, worker_task_service
from tests.conftest import auth_header
from tests.support.async_db import make_async_issue, make_async_user

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio

PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00"
    b"\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00"
    b"\x00\x00\x00IEND\xaeB`\x82"
)
POOR_VERIFICATION = {"is_resolved": False, "resolution_quality": "poor", "notes": "Still there"}
GOOD_VERIFICATION = {"is_resolved": True, "resolution_quality": "good", "notes": "Fixed"}


@pytest.fixture
def notify(monkeypatch):
    """Every issue notification, captured; reassignment after a rejection does nothing."""
    captured = AsyncMock()
    monkeypatch.setattr(issue_command_service, "notify_about_issue", captured)
    monkeypatch.setattr(worker_task_service, "notify_about_issue", captured)
    monkeypatch.setattr(worker_task_service, "reassign_reopened_issue", AsyncMock())
    return captured


@pytest.fixture
def photo_checks(monkeypatch):
    """Storage answers with a URL; the AI check answers with whatever the test sets."""
    monkeypatch.setattr(
        "app.integrations.storage.storage_client.upload_image_or_raise",
        lambda *args, **kwargs: "https://img.example/after.png",
    )
    verify = AsyncMock(return_value=GOOD_VERIFICATION)
    monkeypatch.setattr("app.services.issue_ai_service.verify_resolution", verify)
    return verify


def _alerted(notify, key):
    return {call.args[2] for call in notify.await_args_list if call.args[3] == key}


async def _task(async_session, worker, **fields):
    reporter = await make_async_user(async_session)
    fields.setdefault("status", "assigned")
    return await make_async_issue(async_session, reporter, assigned_worker_id=worker.id, **fields)


async def _issue_row(async_session, issue_id):
    return await async_session.scalar(
        select(Issue).where(Issue.id == issue_id).execution_options(populate_existing=True)
    )


async def _reward_events(async_session, issue_id):
    rows = await async_session.execute(
        select(RewardTransaction.user_id, RewardTransaction.event_type).where(
            RewardTransaction.reference_id == issue_id
        )
    )
    return set(rows.all())


async def _ward_admins(async_session, async_hierarchy):
    here = await make_async_user(
        async_session, UserRole.WARD_ADMIN, ward_id=async_hierarchy["ward"].id
    )
    elsewhere = await make_async_user(
        async_session, UserRole.WARD_ADMIN, ward_id=async_hierarchy["other_ward"].id
    )
    return here, elsewhere


# ── Reads ─────────────────────────────────────────────────────────────────────


async def test_worker_task_list_omits_deleted_issues(async_client, async_session):
    worker = await make_async_user(async_session, UserRole.WORKER)
    live = await _task(async_session, worker)
    await _task(async_session, worker, is_deleted=True)

    current = await async_client.get("/api/v1/workers/me/tasks", headers=auth_header(worker))

    assert current.status_code == 200, current.text
    assert [task["id"] for task in current.json()["data"]] == [str(live.id)]


async def test_worker_task_list_puts_the_most_severe_first(async_client, async_session):
    worker = await make_async_user(async_session, UserRole.WORKER)
    low = await _task(async_session, worker, severity="low")
    high = await _task(async_session, worker, severity="high", status="in_progress")

    response = await async_client.get("/api/v1/workers/me/tasks", headers=auth_header(worker))

    assert [task["id"] for task in response.json()["data"]] == [str(high.id), str(low.id)]


async def test_worker_task_list_does_not_leak_the_reporter_phone(async_client, async_session):
    worker = await make_async_user(async_session, UserRole.WORKER)
    reporter = await make_async_user(async_session, phone="+919812345678", name="Reporter Rita")
    await make_async_issue(async_session, reporter, assigned_worker_id=worker.id, status="assigned")

    response = await async_client.get("/api/v1/workers/me/tasks", headers=auth_header(worker))

    assert response.status_code == 200, response.text
    assert "+919812345678" not in response.text


async def test_worker_task_history_defaults_to_finished_tasks_and_pages(
    async_client, async_session
):
    worker = await make_async_user(async_session, UserRole.WORKER)
    resolved = await _task(async_session, worker, status="resolved")
    await _task(async_session, worker, status="in_progress")

    response = await async_client.get(
        "/api/v1/workers/me/tasks/history", headers=auth_header(worker)
    )

    page = response.json()["data"]
    assert page["total"] == 1
    assert [task["id"] for task in page["items"]] == [str(resolved.id)]


@pytest.mark.parametrize(
    "path", ["/api/v1/workers/me/tasks/history", "/api/v1/workers/me/tasks/history"]
)
async def test_worker_task_history_returns_422_for_unknown_status(
    async_client, async_session, path
):
    worker = await make_async_user(async_session, UserRole.WORKER)

    response = await async_client.get(
        path, params={"status": "escalated"}, headers=auth_header(worker)
    )

    assert response.status_code == 422


async def test_worker_tasks_return_403_for_a_citizen(async_client, async_session):
    citizen = await make_async_user(async_session)

    response = await async_client.get("/api/v1/workers/me/tasks", headers=auth_header(citizen))

    assert response.status_code == 403


async def test_worker_stats_count_today_and_skip_deleted_issues(async_client, async_session):
    worker = await make_async_user(async_session, UserRole.WORKER)
    await _task(async_session, worker, status="in_progress")
    await _task(async_session, worker, status="assigned", is_deleted=True)

    response = await async_client.get("/api/v1/workers/me/stats", headers=auth_header(worker))

    assert response.status_code == 200, response.text
    stats = response.json()["data"]
    assert stats["tasks_pending"] == 1
    assert stats["tasks_assigned_today"] == 1


async def test_worker_stats_say_whether_the_worker_is_online_and_taking_tasks(
    async_client, async_session
):
    """The profile's "Accepting new tasks" switch had no field to read, so it always showed on."""
    worker = await make_async_user(
        async_session, UserRole.WORKER, is_online=True, is_available=False
    )

    response = await async_client.get("/api/v1/workers/me/stats", headers=auth_header(worker))

    assert response.status_code == 200, response.text
    assert response.json()["data"]["is_online"] is True
    assert response.json()["data"]["is_available"] is False


# ── Accept, reject, block ─────────────────────────────────────────────────────


async def test_accepting_a_task_starts_it_and_tells_the_reporter(
    async_client, async_session, notify
):
    worker = await make_async_user(async_session, UserRole.WORKER)
    task = await _task(async_session, worker)

    response = await async_client.post(
        f"/api/v1/workers/me/tasks/{task.id}/accept", headers=auth_header(worker)
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"]["status"] == "in_progress"
    assert task.reporter_id in _alerted(notify, "in_progress")


async def test_accepting_a_task_stamps_started_at_when_work_begins(
    async_client, async_session, notify
):
    worker = await make_async_user(async_session, UserRole.WORKER)
    task = await _task(async_session, worker)

    response = await async_client.post(
        f"/api/v1/workers/me/tasks/{task.id}/accept", headers=auth_header(worker)
    )

    assert response.status_code == 200, response.text
    row = await _issue_row(async_session, task.id)
    assert row.started_at is not None
    assert response.json()["data"]["started_at"] is not None


async def test_accepting_a_deleted_task_returns_404(async_client, async_session, notify):
    worker = await make_async_user(async_session, UserRole.WORKER)
    task = await _task(async_session, worker, is_deleted=True)

    response = await async_client.post(
        f"/api/v1/workers/me/tasks/{task.id}/accept", headers=auth_header(worker)
    )

    assert response.status_code == 404


async def test_accepting_another_workers_task_returns_404(async_client, async_session, notify):
    worker = await make_async_user(async_session, UserRole.WORKER)
    other = await make_async_user(async_session, UserRole.WORKER)
    task = await _task(async_session, other)

    response = await async_client.post(
        f"/api/v1/workers/me/tasks/{task.id}/accept", headers=auth_header(worker)
    )

    assert response.status_code == 404


async def test_rejecting_a_task_reopens_it_and_remembers_the_worker(
    async_client, async_session, notify
):
    worker = await make_async_user(async_session, UserRole.WORKER)
    task = await _task(async_session, worker)

    response = await async_client.post(
        f"/api/v1/workers/me/tasks/{task.id}/reject",
        headers=auth_header(worker),
        json={"action": "reject", "reason": "Needs a crane"},
    )

    assert response.status_code == 200, response.text
    row = await _issue_row(async_session, task.id)
    assert row.status == "open"
    assert row.assigned_worker_id is None
    assert str(worker.id) in row.rejected_by_ids
    assert row.resolution_notes is None


async def test_rejection_reason_is_an_internal_note_and_the_reporter_is_told_once(
    async_client, async_session, notify
):
    """B52: the reason went into resolution_notes, which every citizen reads. B43: the
    reporter hears of the handover from the rejection notice, not again from reassignment."""
    worker = await make_async_user(async_session, UserRole.WORKER)
    task = await _task(async_session, worker)
    reason = "The shopkeeper threatened me"

    response = await async_client.post(
        f"/api/v1/workers/me/tasks/{task.id}/reject",
        headers=auth_header(worker),
        json={"action": "reject", "reason": reason},
    )
    reporter = await async_session.get(User, task.reporter_id)
    shown = await async_client.get(f"/api/v1/issues/{task.id}", headers=auth_header(reporter))

    assert response.status_code == 200, response.text
    notes = (
        await async_session.execute(
            select(IssueComment.author_id, IssueComment.body, IssueComment.is_internal).where(
                IssueComment.issue_id == task.id
            )
        )
    ).all()
    assert notes == [(worker.id, f"Handed this task back: {reason}", True)]
    assert reason not in shown.text
    assert _alerted(notify, "rejection") == {task.reporter_id}
    reassignment = worker_task_service.reassign_reopened_issue.await_args
    assert (reassignment.args[1], reassignment.kwargs) == (
        task.id,
        {"should_tell_reporter": False},
    )


async def test_the_third_rejection_escalates_to_the_admins_over_the_issue(
    async_client, async_session, async_hierarchy, notify
):
    here, elsewhere = await _ward_admins(async_session, async_hierarchy)
    worker = await make_async_user(async_session, UserRole.WORKER)
    task = await _task(
        async_session, worker, ward_id=async_hierarchy["ward"].id, reassignment_count=2
    )

    response = await async_client.post(
        f"/api/v1/workers/me/tasks/{task.id}/reject", headers=auth_header(worker), json={}
    )

    assert response.status_code == 200, response.text
    assert (await _issue_row(async_session, task.id)).is_escalated is True
    assert here.id in _alerted(notify, "escalation")
    assert elsewhere.id not in _alerted(notify, "escalation")


async def test_blocking_a_task_alerts_the_admins_over_the_issue(
    async_client, async_session, async_hierarchy, notify
):
    here, elsewhere = await _ward_admins(async_session, async_hierarchy)
    worker = await make_async_user(async_session, UserRole.WORKER)
    task = await _task(async_session, worker, ward_id=async_hierarchy["ward"].id)

    response = await async_client.post(
        f"/api/v1/workers/me/tasks/{task.id}/block",
        json={"reason": "Road closed"},
        headers=auth_header(worker),
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"]["is_blocked"] is True
    assert here.id in _alerted(notify, "blocked")
    assert elsewhere.id not in _alerted(notify, "blocked")


# ── Resolve ───────────────────────────────────────────────────────────────────


async def test_resolving_a_task_pays_the_worker_and_the_reporter(
    async_client, async_session, notify, photo_checks
):
    worker = await make_async_user(async_session, UserRole.WORKER)
    task = await _task(async_session, worker, status="in_progress")

    response = await async_client.post(
        f"/api/v1/workers/me/tasks/{task.id}/resolve",
        headers=auth_header(worker),
        files=[("after_photo", ("after.png", PNG, "image/png"))],
        data={"resolution_notes": "Filled and levelled"},
    )

    assert response.status_code == 200, response.text
    resolved = response.json()["data"]
    assert resolved["status"] == "resolved"
    assert resolved["after_photos"] == ["https://img.example/after.png"]
    events = await _reward_events(async_session, task.id)
    assert (worker.id, "resolve_issue") in events
    assert (task.reporter_id, "issue_resolved") in events
    assert task.reporter_id in _alerted(notify, "resolution")


async def test_resolving_through_patch_pays_the_same_points_as_the_task_route(
    async_client, async_session, notify
):
    worker = await make_async_user(async_session, UserRole.WORKER)
    task = await _task(async_session, worker, status="in_progress")

    response = await async_client.patch(
        f"/api/v1/issues/{task.id}", headers=auth_header(worker), json={"status": "resolved"}
    )

    assert response.status_code == 200, response.text
    events = await _reward_events(async_session, task.id)
    assert (worker.id, "resolve_issue") in events
    assert (task.reporter_id, "issue_resolved") in events
    assert task.reporter_id in _alerted(notify, "resolution")


async def test_a_poor_resolution_alerts_the_admins_over_the_issue(
    async_client, async_session, async_hierarchy, notify, photo_checks
):
    photo_checks.return_value = POOR_VERIFICATION
    here, elsewhere = await _ward_admins(async_session, async_hierarchy)
    worker = await make_async_user(async_session, UserRole.WORKER)
    task = await _task(
        async_session, worker, status="in_progress", ward_id=async_hierarchy["ward"].id
    )

    response = await async_client.post(
        f"/api/v1/workers/me/tasks/{task.id}/resolve",
        headers=auth_header(worker),
        files=[("after_photo", ("after.png", PNG, "image/png"))],
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"]["ai_resolution_quality"] == "poor"
    assert here.id in _alerted(notify, "poor_resolution")
    assert elsewhere.id not in _alerted(notify, "poor_resolution")


async def test_resolving_a_task_not_in_progress_returns_400(
    async_client, async_session, notify, photo_checks
):
    worker = await make_async_user(async_session, UserRole.WORKER)
    task = await _task(async_session, worker, status="assigned")

    response = await async_client.post(
        f"/api/v1/workers/me/tasks/{task.id}/resolve",
        headers=auth_header(worker),
        files=[("after_photo", ("after.png", PNG, "image/png"))],
    )

    assert response.status_code == 400
    photo_checks.assert_not_awaited()


async def test_resolving_a_task_reassigned_during_the_upload_returns_409(
    async_client, async_session, notify, monkeypatch
):
    worker = await make_async_user(async_session, UserRole.WORKER)
    other = await make_async_user(async_session, UserRole.WORKER)
    task = await _task(async_session, worker, status="in_progress")

    async def reassign_while_checking(*args, **kwargs):
        row = await _issue_row(async_session, task.id)
        row.assigned_worker_id = other.id
        await async_session.flush()
        return GOOD_VERIFICATION

    monkeypatch.setattr(
        "app.integrations.storage.storage_client.upload_image_or_raise",
        lambda *args, **kwargs: "https://img.example/after.png",
    )
    monkeypatch.setattr("app.services.issue_ai_service.verify_resolution", reassign_while_checking)

    response = await async_client.post(
        f"/api/v1/workers/me/tasks/{task.id}/resolve",
        headers=auth_header(worker),
        files=[("after_photo", ("after.png", PNG, "image/png"))],
    )

    assert response.status_code == 409

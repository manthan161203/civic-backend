"""Offline sync on /api/v1/sync and /sync, through the online services.

Ported from the sync tests in test_sync_actions.py: an offline report files an issue dated
when it was written and returns its id, a replay applies nothing twice and returns the same
id, a worker's note is an internal comment dated when it was written, start_task starts work.

Before this:
- an action's timestamp was taken as given, so a report could be dated years back;
- any signed-in user could set a location through sync, and an older fix overwrote a newer one;
- a worker could accept a deleted task;
- a client_id longer than the column answered "could not be applied" instead of 422.
"""

import uuid
from datetime import timedelta

import pytest
import pytest_asyncio
from sqlalchemy import func, select

from app.constants.enums import IssueStatus, UserRole
from app.core.time import now_utc
from app.models.issue_comment_model import IssueComment
from app.models.issue_model import Issue
from app.models.reward_model import RewardTransaction
from app.models.synced_action_model import SyncedAction
from app.models.user_model import User
from tests.conftest import auth_header
from tests.support.async_db import make_async_issue, make_async_user

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio

SYNC = "/api/v1/sync"


@pytest_asyncio.fixture
async def people(async_session, covered_ward):
    return dict(
        citizen=await make_async_user(async_session),
        worker=await make_async_user(async_session, UserRole.WORKER),
    )


def _action(kind, *, hours_ago=2.0, **fields):
    return {
        "action": kind,
        "client_id": fields.pop("client_id", str(uuid.uuid4())),
        "timestamp": (now_utc() - timedelta(hours=hours_ago)).isoformat(),
        "payload": fields.pop("payload", {}),
        **fields,
    }


def _report_action(client_id=None, **payload):
    return _action(
        "create_issue",
        client_id=client_id or str(uuid.uuid4()),
        payload={
            "issue_type": "pothole",
            "latitude": 23.0225,
            "longitude": 72.5714,
            "description": "Written while underground",
            **payload,
        },
    )


async def _sync(async_session, async_client, user, *actions, path=SYNC):
    # The service rolls back a failed action. In production that only expires the signed-in
    # user; here the user is a flushed test row, so it is committed (a savepoint release)
    # first, as it would be in a real database.
    await async_session.commit()
    response = await async_client.post(
        path, headers=auth_header(user), json={"actions": list(actions)}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    return (body["data"] if path == SYNC else body)["results"]


async def _count(async_session, model, *conditions):
    return await async_session.scalar(select(func.count()).select_from(model).where(*conditions))


# ── create_issue ──────────────────────────────────────────────────────────────


async def test_offline_report_files_an_issue_dated_when_it_was_written(
    async_client, async_session, people
):
    action = _report_action()

    [result] = await _sync(async_session, async_client, people["citizen"], action)

    assert result["success"] is True, result
    issue = await async_session.get(Issue, uuid.UUID(result["resource_id"]))
    assert issue.reporter_id == people["citizen"].id
    assert issue.before_photos == []
    assert abs(issue.created_at - (now_utc() - timedelta(hours=2))) < timedelta(minutes=1)


async def test_offline_report_confirmed_as_a_different_problem_is_not_a_duplicate(
    async_client, async_session, people
):
    """B41: the offline path builds the same IssueCreate, so it carries the citizen's choice."""
    await make_async_issue(
        async_session, people["citizen"], latitude=23.0225, longitude=72.5714, issue_type="pothole"
    )
    linked = _report_action()
    confirmed = _report_action(confirmed_not_duplicate=True)

    results = await _sync(async_session, async_client, people["citizen"], linked, confirmed)

    linked_issue, confirmed_issue = [
        await async_session.get(Issue, uuid.UUID(result["resource_id"])) for result in results
    ]
    assert linked_issue.is_duplicate is True
    assert (confirmed_issue.is_duplicate, confirmed_issue.parent_issue_id) == (False, None)


async def test_offline_report_replay_returns_the_same_issue_and_pays_once(
    async_client, async_session, people
):
    action = _report_action(client_id="rep-replay")

    [first] = await _sync(async_session, async_client, people["citizen"], action)
    [second] = await _sync(
        async_session, async_client, people["citizen"], action, path="/api/v1/sync"
    )

    assert (second["duplicate"], second["resource_id"]) == (True, first["resource_id"])
    citizen_id = people["citizen"].id
    assert await _count(async_session, Issue, Issue.reporter_id == citizen_id) == 1
    awards = await _count(
        async_session,
        RewardTransaction,
        RewardTransaction.user_id == citizen_id,
        RewardTransaction.event_type == "report_issue",
    )
    assert awards == 1
    stored = await async_session.scalar(
        select(SyncedAction).where(SyncedAction.client_id == "rep-replay")
    )
    assert (stored.action, str(stored.resource_id)) == ("create_issue", first["resource_id"])


async def test_offline_reports_in_one_batch_each_get_an_issue(async_client, async_session, people):
    results = await _sync(
        async_session,
        async_client,
        people["citizen"],
        _report_action(),
        _report_action(issue_type="garbage", latitude=23.1, longitude=72.6),
    )

    assert all(result["success"] for result in results), results
    assert len({result["resource_id"] for result in results}) == 2


@pytest.mark.parametrize(
    ("payload", "field"),
    [({"issue_type": "unicorn"}, "issue_type"), ({"latitude": 999}, "latitude")],
)
async def test_offline_report_validates_through_the_shared_schema(
    async_client, async_session, people, payload, field
):
    [result] = await _sync(
        async_session, async_client, people["citizen"], _report_action(**payload)
    )

    assert result["success"] is False
    assert field in result["error"]


async def test_workers_cannot_file_issues_through_sync(async_client, async_session, people):
    [result] = await _sync(async_session, async_client, people["worker"], _report_action())

    assert result["success"] is False
    assert "citizen" in result["error"].lower()


@pytest.mark.parametrize(("hours_ago", "reason"), [(24 * 365 * 6, "7 days"), (-2, "future")])
async def test_offline_action_out_of_the_time_window_fails_alone(
    async_client, async_session, people, hours_ago, reason
):
    stale = _report_action()
    stale["timestamp"] = (now_utc() - timedelta(hours=hours_ago)).isoformat()

    stale_result, fine_result = await _sync(
        async_session, async_client, people["citizen"], stale, _report_action()
    )

    assert stale_result["success"] is False
    assert reason in stale_result["error"]
    assert fine_result["success"] is True
    citizen_id = people["citizen"].id
    assert await _count(async_session, Issue, Issue.reporter_id == citizen_id) == 1


async def test_a_failed_action_is_not_recorded_and_can_be_retried(
    async_client, async_session, people
):
    bad = _report_action(client_id="retry-me", latitude=999)
    good = _report_action(client_id="retry-me")

    [failed] = await _sync(async_session, async_client, people["citizen"], bad)
    [retried] = await _sync(async_session, async_client, people["citizen"], good)

    assert failed["success"] is False
    assert (retried["success"], retried["duplicate"]) == (True, False)


async def test_an_unknown_action_fails_alone(async_client, async_session, people):
    unknown, fine = await _sync(
        async_session,
        async_client,
        people["worker"],
        _action("teleport"),
        _action("update_location", payload={"latitude": 1.0, "longitude": 2.0}),
    )

    assert unknown["success"] is False
    assert "Unknown action" in unknown["error"]
    assert fine["success"] is True


@pytest.mark.parametrize(
    "change",
    [
        {"client_id": "x" * 300},
        {"timestamp": "2026-07-29T08:15:00"},
    ],
)
async def test_sync_returns_422_for_a_malformed_action(async_client, async_session, people, change):
    action = {**_action("update_location"), **change}

    response = await async_client.post(
        SYNC, headers=auth_header(people["worker"]), json={"actions": [action]}
    )

    assert response.status_code == 422, response.text


# ── Worker actions ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("kind", ["accept_task", "start_task"])
async def test_accepting_or_starting_a_task_puts_it_in_progress(
    async_client, async_session, people, kind
):
    issue = await make_async_issue(
        async_session,
        people["citizen"],
        assigned_worker_id=people["worker"].id,
        status=IssueStatus.ASSIGNED,
    )

    [result] = await _sync(
        async_session, async_client, people["worker"], _action(kind, issue_id=str(issue.id))
    )

    assert result["success"] is True, result
    await async_session.refresh(issue)
    assert issue.status == IssueStatus.IN_PROGRESS


async def test_accepting_a_deleted_task_fails(async_client, async_session, people):
    issue = await make_async_issue(
        async_session,
        people["citizen"],
        assigned_worker_id=people["worker"].id,
        status=IssueStatus.ASSIGNED,
        is_deleted=True,
    )

    [result] = await _sync(
        async_session,
        async_client,
        people["worker"],
        _action("accept_task", issue_id=str(issue.id)),
    )

    assert result["success"] is False


async def test_a_citizen_cannot_set_a_location_through_sync(async_client, async_session, people):
    location = _action("update_location", payload={"latitude": 1.0, "longitude": 2.0})

    [result] = await _sync(async_session, async_client, people["citizen"], location)

    assert result["success"] is False
    citizen = await async_session.get(User, people["citizen"].id)
    assert citizen.latitude is None


async def test_an_older_offline_fix_does_not_overwrite_a_newer_one(
    async_client, async_session, people
):
    worker = people["worker"]
    worker.latitude, worker.longitude, worker.location_updated_at = 10.0, 10.0, now_utc()
    await async_session.flush()
    stale = _action("update_location", hours_ago=2, payload={"latitude": 20.0, "longitude": 20.0})

    [result] = await _sync(async_session, async_client, worker, stale)

    assert result["success"] is True
    await async_session.refresh(worker)
    assert (worker.latitude, worker.longitude) == (10.0, 10.0)


async def test_an_offline_fix_is_dated_when_it_was_taken(async_client, async_session, people):
    worker = people["worker"]
    fix = _action("update_location", hours_ago=1, payload={"latitude": 20.0, "longitude": 21.0})

    await _sync(async_session, async_client, worker, fix)

    await async_session.refresh(worker)
    assert (worker.latitude, worker.longitude) == (20.0, 21.0)
    assert now_utc() - worker.location_updated_at > timedelta(minutes=55)


@pytest.mark.parametrize("key", ["notes", "note"])
async def test_an_offline_note_is_an_internal_comment_dated_when_written(
    async_client, async_session, people, key
):
    issue = await make_async_issue(
        async_session,
        people["citizen"],
        assigned_worker_id=people["worker"].id,
        status=IssueStatus.ASSIGNED,
    )
    note = _action(
        "add_note", hours_ago=3, issue_id=str(issue.id), payload={key: "needed a jackhammer"}
    )

    [result] = await _sync(async_session, async_client, people["worker"], note)

    assert result["success"] is True, result
    comment = await async_session.scalar(
        select(IssueComment).where(IssueComment.issue_id == issue.id)
    )
    assert (comment.body, comment.author_id, comment.is_internal) == (
        "needed a jackhammer",
        people["worker"].id,
        True,
    )
    assert abs(comment.created_at - (now_utc() - timedelta(hours=3))) < timedelta(minutes=1)
    await async_session.refresh(issue)
    assert issue.resolution_notes is None


async def test_an_offline_note_on_someone_elses_task_is_refused(
    async_client, async_session, people
):
    issue_id = (await make_async_issue(async_session, people["citizen"])).id
    note = _action("add_note", issue_id=str(issue_id), payload={"notes": "not mine"})

    [result] = await _sync(async_session, async_client, people["worker"], note)

    assert result["success"] is False
    assert await _count(async_session, IssueComment, IssueComment.issue_id == issue_id) == 0


async def test_a_replayed_note_is_posted_once(async_client, async_session, people):
    issue_id = (
        await make_async_issue(
            async_session,
            people["citizen"],
            assigned_worker_id=people["worker"].id,
            status=IssueStatus.ASSIGNED,
        )
    ).id
    note = _action("add_note", issue_id=str(issue_id), payload={"notes": "fixed the kerb"})

    await _sync(async_session, async_client, people["worker"], note)
    [replay] = await _sync(async_session, async_client, people["worker"], note)

    assert replay["duplicate"] is True
    assert await _count(async_session, IssueComment, IssueComment.issue_id == issue_id) == 1


async def test_a_bad_location_writes_nothing_and_leaks_no_raw_error(
    async_client, async_session, people
):
    worker_id = people["worker"].id
    bad = _action("update_location", payload={"latitude": 12.5, "longitude": "not-a-number"})

    [result] = await _sync(async_session, async_client, people["worker"], bad)

    assert result["success"] is False
    assert "invalid literal" not in result["error"].lower()
    worker = await async_session.get(User, worker_id)
    assert (worker.latitude, worker.longitude) == (None, None)

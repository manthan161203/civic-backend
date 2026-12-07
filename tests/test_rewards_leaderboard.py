"""One leaderboard on the reward ledger, on /api/v1/rewards and every legacy board (B21).

Before this, the worker app ranked by finished tasks x rating with its own levels, the
admin console did the same under "score", and only /leaderboard/* used the ledger. Ranks
restarted at 1 on every page, the window set the level, the mobile app's page/size were
ignored (ten rows, always), deleted issues counted as completed work, and an unnamed
worker showed as their phone number. Points also stayed paid when a resolution was undone.

The window tests are ported from tests/test_leaderboard_period.py, which ran on the sync
session the moved routes no longer read.
"""

from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select

from app.constants.enums import UserRole
from app.core.time import now_utc
from app.models.issue_model import Issue
from app.models.reward_model import RewardTransaction, UserBadge
from app.services import dispute_service, issue_command_service
from tests.conftest import auth_header
from tests.support.async_db import make_async_issue, make_async_user

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio


async def _award(async_session, user, points, *, days_ago=0, event_type="report_issue"):
    async_session.add(
        RewardTransaction(
            user_id=user.id,
            event_type=event_type,
            points=points,
            created_at=now_utc() - timedelta(days=days_ago),
        )
    )
    await async_session.flush()


async def _board(async_client, caller, role="citizens", **params):
    response = await async_client.get(
        f"/leaderboard/{role}", params=params, headers=auth_header(caller)
    )
    assert response.status_code == 200, response.text
    return response.json()


def _entry(board, user):
    return next((entry for entry in board if entry["user_id"] == str(user.id)), None)


async def _points(async_session, user):
    total = await async_session.scalar(
        select(func.sum(RewardTransaction.points)).where(RewardTransaction.user_id == user.id)
    )
    return int(total or 0)


# ── The window ────────────────────────────────────────────────────────────────


async def test_leaderboard_window_excludes_older_points_and_drops_the_idle(
    async_client, async_session
):
    caller = await make_async_user(async_session)
    recent = await make_async_user(async_session, name="Recent")
    veteran = await make_async_user(async_session, name="Veteran")
    await _award(async_session, recent, 40, days_ago=1)
    await _award(async_session, veteran, 900, days_ago=300)

    all_time = await _board(async_client, caller, limit=50)
    weekly = await _board(async_client, caller, limit=50, days=7)

    assert _entry(all_time, veteran)["rank"] < _entry(all_time, recent)["rank"]
    assert _entry(weekly, veteran) is None
    assert _entry(weekly, recent)["total_points"] == 40


async def test_leaderboard_level_and_badges_stay_lifetime_in_a_window(async_client, async_session):
    caller = await make_async_user(async_session)
    veteran = await make_async_user(async_session, name="Veteran")
    await _award(async_session, veteran, 500, days_ago=200)
    await _award(async_session, veteran, 5, days_ago=1)
    async_session.add(UserBadge(user_id=veteran.id, badge_key="first_report"))
    await async_session.flush()

    weekly = _entry(await _board(async_client, caller, limit=50, days=7), veteran)

    assert weekly["total_points"] == 5
    assert weekly["badge_count"] == 1
    # 505 lifetime points is level 3; the window's 5 points used to make it level 1.
    assert (weekly["level"], weekly["level_name"]) == (3, "Contributor")


async def test_leaderboard_ranks_continue_across_pages(async_client, async_session):
    caller = await make_async_user(async_session)
    for points in (30, 20, 10):
        await _award(async_session, await make_async_user(async_session), points)

    second_page = await _board(async_client, caller, limit=1, offset=1)
    current = await async_client.get(
        "/api/v1/rewards/leaderboard",
        params={"role": "citizen", "page": 3, "size": 1},
        headers=auth_header(caller),
    )

    assert [entry["rank"] for entry in second_page] == [2]
    page = current.json()["data"]
    assert [entry["rank"] for entry in page["items"]] == [3]
    assert page["total"] == 3


async def test_legacy_leaderboard_honours_the_page_and_size_the_app_sends(
    async_client, async_session
):
    caller = await make_async_user(async_session)
    for _ in range(12):
        await _award(async_session, await make_async_user(async_session), 5)

    board = await _board(async_client, caller, page=1, size=50)

    assert len(board) == 12


async def test_worker_task_counts_follow_the_window_and_skip_deleted_issues(
    async_client, async_session
):
    caller = await make_async_user(async_session)
    worker = await make_async_user(async_session, UserRole.WORKER, name="Windowed")
    await _award(async_session, worker, 5, days_ago=1, event_type="resolve_issue")
    for days_ago, rating, is_deleted in ((1, 5, False), (200, 1, False), (1, 1, True)):
        await make_async_issue(
            async_session,
            caller,
            assigned_worker_id=worker.id,
            status="resolved",
            resolved_at=now_utc() - timedelta(days=days_ago),
            citizen_rating=rating,
            is_deleted=is_deleted,
        )

    all_time = _entry(await _board(async_client, caller, role="workers", limit=50), worker)
    weekly = _entry(await _board(async_client, caller, role="workers", limit=50, days=7), worker)

    assert all_time["tasks_completed"] == 2
    assert weekly["tasks_completed"] == 1
    assert weekly["avg_rating"] == 5.0


@pytest.mark.parametrize("days", [0, -1, 366])
async def test_leaderboard_returns_422_for_a_window_out_of_range(async_client, async_session, days):
    caller = await make_async_user(async_session)

    response = await async_client.get(
        "/leaderboard/citizens", params={"days": days}, headers=auth_header(caller)
    )

    assert response.status_code == 422


# ── The worker app's and the admin console's boards ──────────────────────────


async def test_worker_board_ranks_by_ledger_points_and_hides_phones(async_client, async_session):
    unnamed = await make_async_user(async_session, UserRole.WORKER, name=None)
    caller = await make_async_user(async_session, UserRole.WORKER, name="Caller")
    await _award(async_session, unnamed, 90, event_type="resolve_issue")
    await _award(async_session, caller, 30, event_type="resolve_issue")

    response = await async_client.get("/workers/leaderboard", headers=auth_header(caller))

    assert response.status_code == 200, response.text
    board = response.json()
    assert [row["total_points"] for row in board] == [90, 30]
    assert board[0]["name"] == "Unknown"
    assert unnamed.phone not in response.text
    assert board[1]["is_me"] is True


async def test_worker_board_shows_the_caller_below_the_top_rows(
    async_client, async_session, monkeypatch
):
    from app.routes import workers

    monkeypatch.setattr(workers, "WORKER_BOARD_ROWS", 1)
    leader = await make_async_user(async_session, UserRole.WORKER)
    caller = await make_async_user(async_session, UserRole.WORKER)
    await _award(async_session, leader, 90, event_type="resolve_issue")
    await _award(async_session, caller, 30, event_type="resolve_issue")

    board = (
        await async_client.get(
            "/workers/leaderboard", params={"period": "weekly"}, headers=auth_header(caller)
        )
    ).json()

    assert [(row["rank"], row["is_me"]) for row in board] == [(1, False), (2, True)]


async def test_admin_board_is_scoped_and_scores_ledger_points(
    async_client, async_session, async_hierarchy
):
    ward = async_hierarchy["ward"]
    here = await make_async_user(async_session, UserRole.WORKER, ward_id=ward.id, name=None)
    away = await make_async_user(
        async_session, UserRole.WORKER, ward_id=async_hierarchy["other_ward"].id
    )
    admin = await make_async_user(async_session, UserRole.WARD_ADMIN, ward_id=ward.id)
    await _award(async_session, here, 45, event_type="resolve_issue")
    await _award(async_session, away, 99, event_type="resolve_issue")

    legacy = await async_client.get("/admin/workers/leaderboard", headers=auth_header(admin))
    current = await async_client.get(
        "/api/v1/admin/workers/leaderboard", headers=auth_header(admin)
    )

    assert legacy.status_code == 200, legacy.text
    [row] = legacy.json()
    assert (row["worker_id"], row["score"], row["name"]) == (str(here.id), 45, "Unknown")
    assert row["phone"] == here.phone
    assert [item["user_id"] for item in current.json()["data"]["items"]] == [str(here.id)]


async def test_reward_summary_has_lifetime_points_rank_and_history(async_client, async_session):
    leader = await make_async_user(async_session)
    caller = await make_async_user(async_session)
    await _award(async_session, leader, 500)
    await _award(async_session, caller, 120)

    response = await async_client.get("/api/v1/rewards/me", headers=auth_header(caller))

    summary = response.json()["data"]
    assert (summary["total_points"], summary["rank"], summary["level"]) == (120, 2, 2)
    assert summary["next_level_points"] == 300
    assert len(summary["recent_transactions"]) == 1


# ── Undoing a resolution ──────────────────────────────────────────────────────


@pytest.fixture
def quiet(monkeypatch):
    """No notifications and no auto-assignment; the ledger is what these tests read."""
    monkeypatch.setattr(issue_command_service, "notify_about_issue", AsyncMock())
    monkeypatch.setattr(issue_command_service, "reassign_reopened_issue", AsyncMock())
    monkeypatch.setattr(dispute_service, "notify_about_issue", AsyncMock())
    monkeypatch.setattr(dispute_service, "reassign_reopened_issue", AsyncMock())


async def _resolved_by_patch(async_client, async_session, worker, reporter):
    issue = await make_async_issue(
        async_session, reporter, status="in_progress", assigned_worker_id=worker.id
    )
    response = await async_client.patch(
        f"/api/v1/issues/{issue.id}", headers=auth_header(worker), json={"status": "resolved"}
    )
    assert response.status_code == 200, response.text
    return issue


async def test_reopening_takes_back_the_resolution_and_a_new_one_pays_again(
    async_client, async_session, quiet
):
    worker = await make_async_user(async_session, UserRole.WORKER)
    reporter = await make_async_user(async_session)
    issue = await _resolved_by_patch(async_client, async_session, worker, reporter)
    paid_worker = await _points(async_session, worker)
    assert paid_worker > 0

    reopened = await async_client.post(
        f"/api/v1/issues/{issue.id}/reopen", headers=auth_header(reporter)
    )
    assert reopened.status_code == 200, reopened.text
    assert await _points(async_session, worker) == 0
    assert await _points(async_session, reporter) == 0

    row = await async_session.get(Issue, issue.id, populate_existing=True)
    row.status, row.assigned_worker_id = "in_progress", worker.id
    await async_session.flush()
    await async_client.patch(
        f"/api/v1/issues/{issue.id}", headers=auth_header(worker), json={"status": "resolved"}
    )
    assert await _points(async_session, worker) == paid_worker


async def test_an_accepted_dispute_takes_back_the_resolution(
    async_client, async_session, async_hierarchy, quiet
):
    worker = await make_async_user(async_session, UserRole.WORKER)
    reporter = await make_async_user(async_session)
    admin = await make_async_user(async_session, UserRole.ADMIN)
    issue = await _resolved_by_patch(async_client, async_session, worker, reporter)
    disputed = await async_client.post(
        f"/api/v1/issues/{issue.id}/disputes",
        headers=auth_header(reporter),
        json={"reason": "The pothole is still there after the rain."},
    )

    await async_client.patch(
        f"/api/v1/admin/disputes/{disputed.json()['data']['id']}",
        headers=auth_header(admin),
        json={"status": "accepted"},
    )

    assert await _points(async_session, worker) == 0

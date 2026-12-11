"""Two requests changing one issue at the same moment, and side effects that fail.

Before this, `update_issue`, `reopen_issue` and `add_photos` read the issue without
a lock and wrote over whatever a parallel request had saved in between; the hourly
reclaim job did the same to a worker who was just starting the task; parallel
photo uploads kept only the last request's photos; the daily report limit was
counted, then inserted, and reset at midnight UTC (05:30 in India); and a side
effect that failed after the issue was saved could still turn the response into a
500, inviting the client to send the report again.
"""

import asyncio
import contextlib
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import delete, func, select, text, update

from app.constants.enums import UserRole
from app.constants.issues import DAILY_ISSUE_LIMIT_CITIZEN
from app.core.exceptions import ConflictError, ValidationError
from app.core.time import now_utc
from app.jobs.assignment_reclaim_job import run_assignment_reclaim_pass
from app.models.issue_model import Issue
from app.models.notification_model import Notification
from app.models.reward_model import RewardTransaction, UserBadge
from app.models.user_model import User
from app.repositories.issue_repository import IssueRepository
from app.schemas.issue_schemas import IssueCreate, IssueUpdate
from app.services import issue_command_service
from app.services.issue_command_service import (
    PhotoKind,
    UploadedPhoto,
    add_photos,
    report_issue,
    update_issue,
)
from tests.conftest import auth_header
from tests.support.async_db import make_async_user

pytest_plugins = ["tests.support.async_db", "tests.support.concurrency"]

pytestmark = pytest.mark.asyncio

PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00"
    b"\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00"
    b"\x00\x00\x00IEND\xaeB`\x82"
)


def _user(role: UserRole = UserRole.CITIZEN, **fields) -> User:
    return User(
        id=uuid.uuid4(),
        phone=f"+9196{uuid.uuid4().int % 10**8:08d}",
        name=f"{role}-race",
        role=role,
        is_active=True,
        language="en",
        **fields,
    )


def _issue(reporter: User, **fields) -> Issue:
    defaults = dict(
        id=uuid.uuid4(),
        reporter_id=reporter.id,
        issue_type="pothole",
        description="race test",
        latitude=22.3,
        longitude=70.8,
        status="open",
        priority="medium",
        severity="medium",
        before_photos=[],
        after_photos=[],
    )
    defaults.update(fields)
    return Issue(**defaults)


@contextlib.asynccontextmanager
async def committed(factory, *rows):
    """Commit ``rows`` so other connections see them, and delete everything they led to."""
    async with factory() as session:
        for row in rows:
            session.add(row)
            await session.flush()
        await session.commit()
    user_ids = [row.id for row in rows if isinstance(row, User)]
    issue_ids = [row.id for row in rows if isinstance(row, Issue)]
    try:
        yield
    finally:
        async with factory() as session:
            await session.execute(delete(Notification).where(Notification.user_id.in_(user_ids)))
            await session.execute(
                delete(RewardTransaction).where(RewardTransaction.user_id.in_(user_ids))
            )
            await session.execute(delete(UserBadge).where(UserBadge.user_id.in_(user_ids)))
            await session.execute(delete(Issue).where(Issue.reporter_id.in_(user_ids)))
            await session.execute(delete(Issue).where(Issue.id.in_(issue_ids)))
            await session.execute(delete(User).where(User.id.in_(user_ids)))
            await session.commit()


async def test_issue_update_returns_409_when_the_issue_stays_locked(committing_session_factory):
    reporter, admin = _user(), _user(UserRole.ADMIN)
    issue = _issue(reporter)
    async with committed(committing_session_factory, reporter, admin, issue):
        async with committing_session_factory() as holder, committing_session_factory() as other:
            await holder.execute(select(Issue.id).where(Issue.id == issue.id).with_for_update())
            await other.execute(text("SET lock_timeout = '200ms'"))
            acting_admin = await other.get(User, admin.id)

            with pytest.raises(ConflictError):
                await update_issue(other, acting_admin, issue.id, IssueUpdate(priority="high"))
            await holder.rollback()


async def test_worker_resolution_is_not_lost_under_an_admin_reassignment(
    committing_session_factory, monkeypatch
):
    """The admin read the issue, the worker's resolution committed, and the admin's write
    then put the resolved issue back to "assigned" with another worker. With a row lock the
    worker's update has to wait until the admin's change is saved."""
    reporter, admin = _user(), _user(UserRole.ADMIN)
    first_worker = _user(UserRole.WORKER)
    second_worker = _user(UserRole.WORKER, is_online=True, is_available=True)
    issue = _issue(reporter, status="in_progress", assigned_worker_id=first_worker.id)
    worker_had_to_wait = False
    get_issue_for_admin = issue_command_service._get_issue_for_admin

    async def read_then_the_worker_resolves(session, issue_id, acting_admin, **kwargs):
        nonlocal worker_had_to_wait
        found = await get_issue_for_admin(session, issue_id, acting_admin, **kwargs)
        async with committing_session_factory() as worker_session:
            await worker_session.execute(text("SET lock_timeout = '300ms'"))
            try:
                await worker_session.execute(
                    update(Issue).where(Issue.id == issue_id).values(status="resolved")
                )
                await worker_session.commit()
            except Exception:
                worker_had_to_wait = True
                await worker_session.rollback()
        return found

    monkeypatch.setattr(
        issue_command_service, "_get_issue_for_admin", read_then_the_worker_resolves
    )
    async with committed(
        committing_session_factory, reporter, admin, first_worker, second_worker, issue
    ):
        async with committing_session_factory() as session:
            acting_admin = await session.get(User, admin.id)
            await update_issue(
                session,
                acting_admin,
                issue.id,
                IssueUpdate(assigned_worker_id=second_worker.id),
            )

    assert worker_had_to_wait


async def test_reclaim_job_skips_an_issue_another_request_is_changing(
    committing_session_factory,
):
    reporter, worker = _user(), _user(UserRole.WORKER)
    issue = _issue(reporter, status="assigned", assigned_worker_id=worker.id)
    async with committed(committing_session_factory, reporter, worker, issue):
        async with committing_session_factory() as holder:
            await holder.execute(select(Issue.id).where(Issue.id == issue.id).with_for_update())
            async with committing_session_factory() as job_session:
                await job_session.execute(text("SET lock_timeout = '300ms'"))
                # The jobs process runs this sync pass the same way: run_sync on asyncpg.
                reclaimed = await job_session.run_sync(
                    run_assignment_reclaim_pass, 60, now_utc() + timedelta(hours=2)
                )
            await holder.rollback()

        async with committing_session_factory() as check:
            status = await check.scalar(select(Issue.status).where(Issue.id == issue.id))
        assert reclaimed == 0
        assert status == "assigned"


async def test_parallel_photo_uploads_keep_every_photo(committing_session_factory, monkeypatch):
    reporter = _user()
    issue = _issue(reporter)
    stored = iter(f"https://photos.test/{index}.png" for index in range(10))
    monkeypatch.setattr(
        "app.integrations.storage.storage_client.upload_image_or_raise",
        lambda *args, **kwargs: next(stored),
    )

    async def no_classification(*args, **kwargs):
        return {}

    monkeypatch.setattr("app.services.issue_ai_service.classify_issue", no_classification)
    requests_that_read = 0
    both_have_read = asyncio.Event()
    find_live = IssueRepository.find_live

    async def find_live_then_wait_for_the_other_request(self, *args, **kwargs):
        nonlocal requests_that_read
        found = await find_live(self, *args, **kwargs)
        requests_that_read += 1
        if requests_that_read == 2:
            both_have_read.set()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(both_have_read.wait(), timeout=0.5)
        return found

    monkeypatch.setattr(IssueRepository, "find_live", find_live_then_wait_for_the_other_request)

    async def upload_one() -> None:
        async with committing_session_factory() as session:
            uploader = await session.get(User, reporter.id)
            await add_photos(
                session,
                uploader,
                issue.id,
                PhotoKind.BEFORE,
                [UploadedPhoto(filename="p.png", content_type="image/png", content=PNG)],
            )

    async with committed(committing_session_factory, reporter, issue):
        await asyncio.gather(upload_one(), upload_one())
        async with committing_session_factory() as check:
            photos = await check.scalar(select(Issue.before_photos).where(Issue.id == issue.id))

    assert len(photos) == 2


async def test_two_parallel_reports_cannot_both_pass_the_daily_limit(
    committing_session_factory, monkeypatch
):
    reporter = _user()
    earlier = [_issue(reporter) for _ in range(DAILY_ISSUE_LIMIT_CITIZEN - 1)]
    requests_that_counted = 0
    both_have_counted = asyncio.Event()
    count_reported_since = IssueRepository.count_reported_since

    async def count_then_wait_for_the_other_request(self, *args, **kwargs):
        nonlocal requests_that_counted
        reported = await count_reported_since(self, *args, **kwargs)
        requests_that_counted += 1
        if requests_that_counted == 2:
            both_have_counted.set()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(both_have_counted.wait(), timeout=0.5)
        return reported

    monkeypatch.setattr(
        IssueRepository, "count_reported_since", count_then_wait_for_the_other_request
    )
    # Side effects (auto-assign, rewards) are not what this test is about.
    monkeypatch.setattr(issue_command_service, "_auto_assign_new_issue", _no_side_effect)
    monkeypatch.setattr(issue_command_service, "award_reward", _no_side_effect)
    # Neither is the ward; the committed rows here have none, and a report needs one (B4).
    monkeypatch.setattr(issue_command_service, "_resolve_report_ward", _no_ward)

    async def report() -> str:
        async with committing_session_factory() as session:
            citizen = await session.get(User, reporter.id)
            try:
                await report_issue(
                    session,
                    citizen,
                    IssueCreate(
                        issue_type="pothole",
                        description="one more pothole",
                        latitude=21.0 + 0.01 * requests_that_counted,
                        longitude=71.0,
                    ),
                )
            except ValidationError:
                return "refused"
            return "reported"

    async with committed(committing_session_factory, reporter, *earlier):
        outcomes = await asyncio.gather(report(), report())

    assert sorted(outcomes) == ["refused", "reported"]


async def _no_side_effect(*args, **kwargs) -> None:
    return None


async def _no_ward(*args, **kwargs) -> tuple[None, None]:
    return None, None


async def test_daily_limit_counts_from_midnight_in_india(async_client, async_session, monkeypatch):
    """At 07:30 IST on 4 December, a report sent at 01:30 IST the same day counts."""
    fixed_now = datetime(2026, 12, 4, 2, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(issue_command_service, "now_utc", lambda: fixed_now)
    citizen = await make_async_user(async_session)
    earlier_today_in_india = datetime(2026, 12, 3, 20, 0, tzinfo=timezone.utc)
    for _ in range(DAILY_ISSUE_LIMIT_CITIZEN):
        async_session.add(_issue(citizen, created_at=earlier_today_in_india))
    await async_session.flush()

    response = await async_client.post(
        "/api/v1/issues",
        headers=auth_header(citizen),
        json={
            "issue_type": "pothole",
            "description": "eleventh today",
            "latitude": 23.5,
            "longitude": 72.5,
        },
    )

    assert response.status_code == 422, response.text


@pytest.mark.usefixtures("covered_ward")
async def test_report_succeeds_when_a_reward_side_effect_rolls_the_session_back(
    async_client, async_session, monkeypatch
):
    """award_event swallows its own database errors with a full rollback, which expired
    every object the request held; the response then failed after the issue was saved."""
    citizen = await make_async_user(async_session)

    def failing_award(db, *args, **kwargs):
        try:
            db.execute(text("SELECT 1 / 0"))
        except Exception:
            db.rollback()

    monkeypatch.setattr("app.services.rewards_service.award_event", failing_award)

    response = await async_client.post(
        "/api/v1/issues",
        headers=auth_header(citizen),
        json={
            "issue_type": "pothole",
            "description": "saved even when rewards fail",
            "latitude": 23.03,
            "longitude": 72.58,
        },
    )
    saved = await async_session.scalar(
        select(func.count()).select_from(Issue).where(Issue.reporter_id == citizen.id)
    )

    assert response.status_code == 201, response.text
    assert saved == 1


@pytest.mark.usefixtures("covered_ward")
async def test_report_succeeds_when_a_side_effect_leaves_the_transaction_broken(
    async_client, async_session, monkeypatch
):
    citizen = await make_async_user(async_session)

    def award_that_swallows_a_database_error(db, *args, **kwargs):
        with contextlib.suppress(Exception):
            db.execute(text("SELECT 1 / 0"))

    monkeypatch.setattr(
        "app.services.rewards_service.award_event", award_that_swallows_a_database_error
    )

    response = await async_client.post(
        "/api/v1/issues",
        headers=auth_header(citizen),
        json={
            "issue_type": "pothole",
            "description": "saved even when a side effect breaks",
            "latitude": 23.04,
            "longitude": 72.59,
        },
    )

    assert response.status_code == 201, response.text


async def test_reopen_reassignment_keeps_a_worker_an_admin_chose_meanwhile(
    async_client, async_session, async_hierarchy, monkeypatch
):
    reporter = await make_async_user(async_session)
    chosen = await make_async_user(async_session, UserRole.WORKER)
    await make_async_user(
        async_session,
        UserRole.WORKER,
        ward_id=async_hierarchy["ward"].id,
        is_online=True,
        is_available=True,
        latitude=22.3,
        longitude=71.2,
    )
    issue = _issue(reporter, status="resolved", ward_id=async_hierarchy["ward"].id)
    async_session.add(issue)
    await async_session.flush()

    from app.repositories.user_repository import UserRepository

    async def admin_assigns_while_admins_are_listed(self, ward_id):
        # Another request assigns a worker between the reopen commit and the reassignment.
        await self.session.execute(
            update(Issue)
            .where(Issue.id == issue.id)
            .values(status="assigned", assigned_worker_id=chosen.id)
        )
        return []

    monkeypatch.setattr(
        UserRepository, "list_active_admins_over_ward", admin_assigns_while_admins_are_listed
    )

    response = await async_client.post(
        f"/api/v1/issues/{issue.id}/reopen", headers=auth_header(reporter)
    )
    worker_id = await async_session.scalar(
        select(Issue.assigned_worker_id).where(Issue.id == issue.id)
    )

    assert response.status_code == 200, response.text
    assert worker_id == chosen.id

"""The reward ledger, badges and the one leaderboard query. Never commits.

Every board ranks users by ledger points inside an optional window. A completed task is
a live issue the worker finished (resolved or closed), counted by when it was resolved;
the average rating is over those same tasks. Level and badge counts are lifetime.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import ColumnElement, Select, func, select

from app.constants.enums import IssueStatus, UserRole
from app.constants.issues import FINISHED_ISSUE_STATUSES
from app.models.issue_model import Issue
from app.models.location_model import Ward
from app.models.reward_model import RewardTransaction, UserBadge
from app.models.user_model import User
from app.repositories.base_repository import BaseRepository


@dataclass(frozen=True)
class RankedUser:
    user: User
    ward_name: Optional[str]
    points: int
    lifetime_points: int
    tasks_completed: int
    avg_rating: Optional[float]
    badge_count: int


@dataclass(frozen=True)
class WorkerWorkload:
    tasks_total: int
    tasks_in_progress: int


def _points_since(since: Optional[datetime]) -> Any:
    statement = select(
        RewardTransaction.user_id, func.sum(RewardTransaction.points).label("points")
    ).group_by(RewardTransaction.user_id)
    if since is not None:
        statement = statement.where(RewardTransaction.created_at >= since)
    return statement.subquery()


def _completed_tasks_since(since: Optional[datetime]) -> Any:
    statement = (
        select(
            Issue.assigned_worker_id.label("user_id"),
            func.count(Issue.id).label("completed"),
            func.avg(Issue.citizen_rating).label("avg_rating"),
        )
        .where(
            Issue.assigned_worker_id.is_not(None),
            Issue.status.in_(FINISHED_ISSUE_STATUSES),
            Issue.is_deleted.is_(False),
        )
        .group_by(Issue.assigned_worker_id)
    )
    if since is not None:
        statement = statement.where(Issue.resolved_at >= since)
    return statement.subquery()


class RewardRepository(BaseRepository[RewardTransaction]):
    model = RewardTransaction

    def _select_ranked(
        self,
        role: UserRole,
        since: Optional[datetime],
        user_filters: Sequence[ColumnElement[bool]],
    ) -> Select[Any]:
        """Active users of ``role`` with ledger points inside the window, most points first."""
        window = _points_since(since)
        lifetime = _points_since(None)
        tasks = _completed_tasks_since(since)
        badges = (
            select(UserBadge.user_id, func.count(UserBadge.id).label("badge_count"))
            .group_by(UserBadge.user_id)
            .subquery()
        )
        return (
            select(
                User,
                func.coalesce(User.ward, Ward.name).label("ward_name"),
                window.c.points,
                func.coalesce(lifetime.c.points, 0).label("lifetime_points"),
                func.coalesce(tasks.c.completed, 0).label("tasks_completed"),
                tasks.c.avg_rating,
                func.coalesce(badges.c.badge_count, 0).label("badge_count"),
            )
            .join(window, window.c.user_id == User.id)
            .outerjoin(lifetime, lifetime.c.user_id == User.id)
            .outerjoin(tasks, tasks.c.user_id == User.id)
            .outerjoin(badges, badges.c.user_id == User.id)
            .outerjoin(Ward, Ward.id == User.ward_id)
            .where(User.role == role, User.is_active.is_(True), *user_filters)
            .order_by(window.c.points.desc(), User.id)
        )

    async def list_ranked(
        self,
        role: UserRole,
        *,
        since: Optional[datetime],
        offset: int,
        limit: int,
        user_filters: Sequence[ColumnElement[bool]] = (),
    ) -> tuple[list[RankedUser], int]:
        statement = self._select_ranked(role, since, user_filters)
        total = await self.session.scalar(
            select(func.count()).select_from(statement.order_by(None).subquery())
        )
        rows = await self.session.execute(statement.offset(offset).limit(limit))
        return [
            RankedUser(
                user=row[0],
                ward_name=row.ward_name,
                points=int(row.points or 0),
                lifetime_points=int(row.lifetime_points),
                tasks_completed=int(row.tasks_completed),
                avg_rating=round(float(row.avg_rating), 2) if row.avg_rating is not None else None,
                badge_count=int(row.badge_count),
            )
            for row in rows.all()
        ], int(total or 0)

    async def find_ranked(
        self, user: User, *, since: Optional[datetime]
    ) -> Optional[tuple[RankedUser, int]]:
        """The user's own row and rank; None when they have no points in the window."""
        rows, _ = await self.list_ranked(
            UserRole(user.role), since=since, offset=0, limit=1, user_filters=[User.id == user.id]
        )
        if not rows:
            return None
        return rows[0], await self.count_ahead_of(user, rows[0].points, since=since)

    async def count_ahead_of(self, user: User, points: int, *, since: Optional[datetime]) -> int:
        """The user's 1-based rank: active users of their role with more points, plus one."""
        window = _points_since(since)
        ahead = await self.session.scalar(
            select(func.count())
            .select_from(User)
            .join(window, window.c.user_id == User.id)
            .where(
                User.role == user.role,
                User.is_active.is_(True),
                window.c.points > points,
            )
        )
        return int(ahead or 0) + 1

    async def total_points(self, user_id: uuid.UUID) -> int:
        total = await self.session.scalar(
            select(func.sum(RewardTransaction.points)).where(RewardTransaction.user_id == user_id)
        )
        return int(total or 0)

    async def list_recent(self, user_id: uuid.UUID, *, limit: int) -> Sequence[RewardTransaction]:
        rows = await self.session.scalars(
            select(RewardTransaction)
            .where(RewardTransaction.user_id == user_id)
            .order_by(RewardTransaction.created_at.desc(), RewardTransaction.id.desc())
            .limit(limit)
        )
        return rows.all()

    async def list_badges(self, user_id: uuid.UUID) -> Sequence[UserBadge]:
        rows = await self.session.scalars(
            select(UserBadge)
            .where(UserBadge.user_id == user_id)
            .order_by(UserBadge.earned_at.desc())
        )
        return rows.all()

    async def find_workloads(
        self, worker_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, WorkerWorkload]:
        """All live tasks and in-progress ones, per worker."""
        if not worker_ids:
            return {}
        rows = await self.session.execute(
            select(
                Issue.assigned_worker_id,
                func.count(Issue.id),
                func.count(Issue.id).filter(Issue.status == IssueStatus.IN_PROGRESS),
            )
            .where(Issue.assigned_worker_id.in_(worker_ids), Issue.is_deleted.is_(False))
            .group_by(Issue.assigned_worker_id)
        )
        return {
            worker_id: WorkerWorkload(tasks_total=int(total), tasks_in_progress=int(in_progress))
            for worker_id, total, in_progress in rows.all()
            if worker_id is not None
        }

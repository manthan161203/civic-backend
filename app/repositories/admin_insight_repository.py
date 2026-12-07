"""Counts for an admin's dashboard, charts and insights, inside their area. Never commits.

Every query starts from ``restrict_to_listable_issues``, so it covers the admin's area and
no deleted issue. The dashboard counted deleted issues, and its "workers online" covered
the whole state.
"""

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import Select, func, select

from app.constants.enums import IssueStatus, UserRole
from app.constants.issues import (
    AI_LOW_CONFIDENCE,
    AI_POOR_RESOLUTION_QUALITY,
    FINISHED_ISSUE_STATUSES,
    OPEN_ISSUE_STATUSES,
)
from app.core.deps import DENY_ALL, get_admin_scope_filter, user_scope_filter
from app.models.issue_model import Issue
from app.models.location_model import Taluka, Ward
from app.models.user_model import User
from app.repositories.base_repository import BaseRepository
from app.repositories.worker_task_repository import ACTIVE_TASK_STATUSES
from app.services.issue_access_service import restrict_to_listable_issues

SECONDS_PER_HOUR = 3600


class AdminInsightRepository(BaseRepository[Issue]):
    model = Issue

    def _scoped(self, admin: User, *columns: Any) -> Select[Any]:
        return restrict_to_listable_issues(select(*columns), admin)

    async def count_dashboard(self, admin: User, since: datetime) -> dict[str, Any]:
        """Open, in progress, finished since ``since``, total, and the average resolution hours."""
        resolution_seconds = func.extract("epoch", Issue.resolved_at) - func.extract(
            "epoch", Issue.created_at
        )
        is_finished = Issue.status.in_(FINISHED_ISSUE_STATUSES)
        row = (
            await self.session.execute(
                self._scoped(
                    admin,
                    func.count().filter(Issue.status == IssueStatus.OPEN),
                    func.count().filter(Issue.status.in_(ACTIVE_TASK_STATUSES)),
                    func.count().filter(is_finished, Issue.resolved_at >= since),
                    func.count(),
                    func.avg(resolution_seconds).filter(
                        is_finished, Issue.resolved_at.is_not(None)
                    ),
                ).select_from(Issue)
            )
        ).one()
        return {
            "open": int(row[0]),
            "in_progress": int(row[1]),
            "finished_since": int(row[2]),
            "total": int(row[3]),
            "avg_resolution_hours": (
                round(float(row[4]) / SECONDS_PER_HOUR, 1) if row[4] is not None else None
            ),
        }

    async def count_workers_online(self, admin: User) -> int:
        count = await self.session.scalar(
            select(func.count(User.id)).where(
                User.role == UserRole.WORKER,
                User.is_active.is_(True),
                User.is_online.is_(True),
                *user_scope_filter(admin),
            )
        )
        return int(count or 0)

    async def count_by(
        self,
        admin: User,
        column: Any,
        *,
        start: datetime,
        end: Optional[datetime] = None,
        date_column: Any = Issue.created_at,
        limit: Optional[int] = None,
    ) -> dict[Any, int]:
        """Issues per value of ``column`` whose ``date_column`` falls in [start, end), most first."""
        statement = (
            self._scoped(admin, column, func.count())
            .select_from(Issue)
            .where(date_column >= start, column.is_not(None))
            .group_by(column)
            .order_by(func.count().desc())
        )
        if end is not None:
            statement = statement.where(date_column < end)
        if limit is not None:
            statement = statement.limit(limit)
        rows = await self.session.execute(statement)
        return {key: int(count) for key, count in rows.all()}

    async def count_ai_quality(self, admin: User) -> dict[str, Any]:
        has_ai = Issue.ai_confidence.is_not(None) | Issue.ai_resolution_quality.is_not(None)
        row = (
            await self.session.execute(
                self._scoped(
                    admin,
                    func.count().filter(has_ai),
                    func.count().filter(
                        Issue.ai_confidence.is_not(None), Issue.ai_confidence < AI_LOW_CONFIDENCE
                    ),
                    func.count().filter(Issue.ai_resolution_quality == AI_POOR_RESOLUTION_QUALITY),
                    func.avg(Issue.ai_confidence),
                    func.count(),
                ).select_from(Issue)
            )
        ).one()
        return {
            "analysed": int(row[0]),
            "low_confidence": int(row[1]),
            "poor_resolutions": int(row[2]),
            "avg_confidence": round(float(row[3]), 3) if row[3] is not None else None,
            "total_issues": int(row[4]),
        }

    async def count_finished_between(self, admin: User, start: datetime, end: datetime) -> int:
        count = await self.session.scalar(
            self._scoped(admin, func.count())
            .select_from(Issue)
            .where(
                Issue.status.in_(FINISHED_ISSUE_STATUSES),
                Issue.resolved_at >= start,
                Issue.resolved_at < end,
            )
        )
        return int(count or 0)

    async def count_ward_period(
        self, admin: User, ward_id: uuid.UUID, start: datetime, end: datetime
    ) -> dict[str, Any]:
        """One ward's issues reported and finished in [start, end), and its average fix time."""
        resolution_seconds = func.extract("epoch", Issue.resolved_at) - func.extract(
            "epoch", Issue.created_at
        )
        finished_in_period = (
            Issue.status.in_(FINISHED_ISSUE_STATUSES),
            Issue.resolved_at >= start,
            Issue.resolved_at < end,
        )
        row = (
            await self.session.execute(
                self._scoped(
                    admin,
                    func.count().filter(Issue.created_at >= start, Issue.created_at < end),
                    func.count().filter(*finished_in_period),
                    func.avg(resolution_seconds).filter(*finished_in_period),
                )
                .select_from(Issue)
                .where(Issue.ward_id == ward_id)
            )
        ).one()
        return {
            "opened": int(row[0]),
            "resolved": int(row[1]),
            "avg_resolution_hours": (
                round(float(row[2]) / SECONDS_PER_HOUR, 1) if row[2] is not None else None
            ),
        }

    async def list_open_in_ward(self, admin: User, ward_id: uuid.UUID) -> Sequence[Issue]:
        rows = await self.session.scalars(
            self._scoped(admin, Issue).where(
                Issue.ward_id == ward_id, Issue.status.in_(OPEN_ISSUE_STATUSES)
            )
        )
        return rows.all()

    async def list_open(self, admin: User) -> Sequence[Issue]:
        rows = await self.session.scalars(
            self._scoped(admin, Issue).where(Issue.status.in_(OPEN_ISSUE_STATUSES))
        )
        return rows.all()

    async def count_open_tasks(self, worker_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, int]:
        if not worker_ids:
            return {}
        rows = await self.session.execute(
            select(Issue.assigned_worker_id, func.count())
            .where(
                Issue.assigned_worker_id.in_(worker_ids),
                Issue.status.in_(ACTIVE_TASK_STATUSES),
                Issue.is_deleted.is_(False),
            )
            .group_by(Issue.assigned_worker_id)
        )
        return {worker_id: int(count) for worker_id, count in rows.all()}

    async def is_ward_in_scope(self, admin: User, ward_id: uuid.UUID) -> bool:
        """Whether the ward lies inside the admin's district, taluka or ward."""
        scope = get_admin_scope_filter(admin)
        if scope.get(DENY_ALL):
            return False
        statement = (
            select(Ward.id).join(Taluka, Taluka.id == Ward.taluka_id).where(Ward.id == ward_id)
        )
        if "ward_id" in scope:
            statement = statement.where(Ward.id == scope["ward_id"])
        elif "taluka_id" in scope:
            statement = statement.where(Ward.taluka_id == scope["taluka_id"])
        elif "district_id" in scope:
            statement = statement.where(Taluka.district_id == scope["district_id"])
        return await self.session.scalar(statement) is not None

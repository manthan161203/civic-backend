"""The issues assigned to one worker. Never commits."""

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import Select, case, func, select

from app.constants.enums import IssueSeverity, IssueStatus
from app.constants.issues import FINISHED_ISSUE_STATUSES
from app.models.issue_model import Issue
from app.repositories.base_repository import BaseRepository
from app.repositories.issue_repository import select_issues_with_people

ACTIVE_TASK_STATUSES = (IssueStatus.ASSIGNED, IssueStatus.IN_PROGRESS)

# Most severe first; an issue without a severity sorts with the medium ones.
_SEVERITY_RANK = case(
    (Issue.severity == IssueSeverity.HIGH, 0),
    (Issue.severity == IssueSeverity.LOW, 2),
    else_=1,
)


class WorkerTaskRepository(BaseRepository[Issue]):
    model = Issue

    def _select_assigned(self, worker_id: uuid.UUID) -> Select[Any]:
        """The worker's issues, with reporter and worker loaded. Deleted issues are not tasks."""
        return select_issues_with_people().where(
            Issue.assigned_worker_id == worker_id, Issue.is_deleted.is_(False)
        )

    async def list_active(self, worker_id: uuid.UUID, *, limit: int) -> Sequence[Issue]:
        """Assigned and in-progress tasks, most severe first, then oldest first."""
        rows = await self.session.scalars(
            self._select_assigned(worker_id)
            .where(Issue.status.in_(ACTIVE_TASK_STATUSES))
            .order_by(_SEVERITY_RANK, Issue.created_at, Issue.id)
            .limit(limit)
        )
        return rows.all()

    def select_history(self, worker_id: uuid.UUID, status: Optional[str]) -> Select[Any]:
        """Tasks in ``status``, or finished ones when none is given; latest first."""
        statuses = (status,) if status else FINISHED_ISSUE_STATUSES
        return (
            self._select_assigned(worker_id)
            .where(Issue.status.in_(statuses))
            .order_by(Issue.resolved_at.desc().nullslast(), Issue.updated_at.desc(), Issue.id)
        )

    async def count_today(self, worker_id: uuid.UUID, since: datetime) -> tuple[int, int, int]:
        """Tasks assigned since ``since``, finished since ``since``, and still open now."""
        is_live = Issue.is_deleted.is_(False)
        row = (
            await self.session.execute(
                select(
                    func.count().filter(Issue.assigned_at >= since),
                    func.count().filter(
                        Issue.status.in_(FINISHED_ISSUE_STATUSES), Issue.resolved_at >= since
                    ),
                    func.count().filter(Issue.status.in_(ACTIVE_TASK_STATUSES)),
                ).where(Issue.assigned_worker_id == worker_id, is_live)
            )
        ).one()
        return int(row[0]), int(row[1]), int(row[2])

    async def average_rating(self, worker_id: uuid.UUID) -> Optional[float]:
        average = await self.session.scalar(
            select(func.avg(Issue.citizen_rating)).where(
                Issue.assigned_worker_id == worker_id,
                Issue.citizen_rating.is_not(None),
                Issue.is_deleted.is_(False),
            )
        )
        return float(average) if average is not None else None

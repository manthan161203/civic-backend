"""Workers as an admin manages them, only inside the admin's area. Never commits.

A worker is inside an admin's area through ``user_scope_filter``, which matches the
worker's ward and taluka as well as their own columns (``user_in_area``).
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import Select, and_, cast, func, not_, or_, select
from sqlalchemy.dialects.postgresql import JSONB

from app.constants.enums import IssueStatus, UserRole
from app.constants.issues import FINISHED_ISSUE_STATUSES
from app.core.deps import user_in_area, user_scope_filter
from app.models.issue_model import Issue
from app.models.user_model import User
from app.models.worker_shift_model import WorkerShift
from app.repositories.base_repository import BaseRepository
from app.repositories.worker_task_repository import ACTIVE_TASK_STATUSES

SECONDS_PER_HOUR = 3600


@dataclass(frozen=True)
class WorkerFilters:
    is_online: Optional[bool] = None
    is_active: Optional[bool] = True
    pending_invite: Optional[bool] = None
    ward: Optional[str] = None
    department: Optional[str] = None
    search: Optional[str] = None


def _live(*conditions: Any) -> list[Any]:
    return [Issue.is_deleted.is_(False), *conditions]


class AdminWorkerRepository(BaseRepository[User]):
    model = User

    def _select_in_scope(self, admin: User) -> Select[Any]:
        return select(User).where(User.role == UserRole.WORKER, *user_scope_filter(admin))

    def select_workers(self, admin: User, filters: WorkerFilters) -> Select[Any]:
        """Workers in the admin's area matching ``filters``.

        ``pending_invite=True`` lists the invited workers who have not signed in yet, the
        rule of ``auth_service.is_pending_worker_invitation``. They stay inactive until
        their first sign-in, so ``is_active`` does not apply to them; deactivation clears
        ``invitation_sent_at``, so a deactivated worker is never listed as pending. The
        other lists leave pending invitations out: "active" and "deactivated" are about
        workers who have signed in.
        """
        statement = self._select_in_scope(admin)
        is_pending_invitation = and_(
            User.must_change_password.is_(True), User.invitation_sent_at.is_not(None)
        )
        if filters.pending_invite is True:
            statement = statement.where(is_pending_invitation)
        else:
            statement = statement.where(not_(is_pending_invitation))
            if filters.is_active is not None:
                statement = statement.where(User.is_active.is_(filters.is_active))
        if filters.is_online is not None:
            statement = statement.where(User.is_online.is_(filters.is_online))
        if filters.ward:
            statement = statement.where(User.ward == filters.ward)
        if filters.department:
            statement = statement.where(User.department == filters.department)
        if filters.search and filters.search.strip():
            pattern = f"%{filters.search.strip()}%"
            statement = statement.where(or_(User.name.ilike(pattern), User.phone.ilike(pattern)))
        return statement.order_by(User.name.nullslast(), User.id)

    async def find_in_scope(
        self, worker_id: uuid.UUID, admin: User, *, for_update: bool = False
    ) -> Optional[User]:
        statement = self._select_in_scope(admin).where(User.id == worker_id)
        if for_update:
            statement = statement.with_for_update().execution_options(populate_existing=True)
        return await self.session.scalar(statement)

    async def list_located(self, admin: User, *, online_only: bool) -> Sequence[User]:
        statement = self._select_in_scope(admin).where(
            User.is_active.is_(True), User.latitude.is_not(None), User.longitude.is_not(None)
        )
        if online_only:
            statement = statement.where(User.is_online.is_(True))
        rows = await self.session.scalars(statement.order_by(User.name.nullslast(), User.id))
        return rows.all()

    async def count_task_stats(self, worker_id: uuid.UUID) -> tuple[int, int, Optional[float]]:
        """Finished tasks, open tasks, and the average citizen rating, over live issues."""
        row = (
            await self.session.execute(
                select(
                    func.count().filter(Issue.status.in_(FINISHED_ISSUE_STATUSES)),
                    func.count().filter(Issue.status.in_(ACTIVE_TASK_STATUSES)),
                    func.avg(Issue.citizen_rating),
                ).where(Issue.assigned_worker_id == worker_id, *_live())
            )
        ).one()
        return int(row[0]), int(row[1]), float(row[2]) if row[2] is not None else None

    async def count_report(self, worker_id: uuid.UUID, since: datetime) -> dict[str, Any]:
        """The worker's live issues created since ``since``, counted the way every board counts."""
        is_finished = Issue.status.in_(FINISHED_ISSUE_STATUSES)
        resolution_seconds = func.extract("epoch", Issue.resolved_at) - func.extract(
            "epoch", Issue.created_at
        )
        row = (
            await self.session.execute(
                select(
                    func.count(),
                    func.count().filter(is_finished),
                    func.count().filter(Issue.status == IssueStatus.IN_PROGRESS),
                    func.avg(resolution_seconds).filter(
                        is_finished, Issue.resolved_at.is_not(None)
                    ),
                    func.avg(Issue.citizen_rating),
                    func.count().filter(Issue.citizen_rating == 5),
                ).where(Issue.assigned_worker_id == worker_id, Issue.created_at >= since, *_live())
            )
        ).one()
        return {
            "total_assigned": int(row[0]),
            "resolved": int(row[1]),
            "in_progress": int(row[2]),
            "rejected_count": await self.count_rejected(worker_id, since),
            "avg_resolution_hours": (
                round(float(row[3]) / SECONDS_PER_HOUR, 1) if row[3] is not None else None
            ),
            "avg_citizen_rating": round(float(row[4]), 2) if row[4] is not None else None,
            "five_star_count": int(row[5]),
        }

    async def count_rejected(self, worker_id: uuid.UUID, since: datetime) -> int:
        """Live issues the worker refused, last changed since ``since``.

        A rejection takes the issue off the worker (``assigned_worker_id`` is cleared),
        so it is found through ``rejected_by_ids``, the JSON list of refusers' ids. The
        issue's ``updated_at`` dates it: a rejection changes the issue, and an issue
        created in the period was also changed in it.
        """
        refused = cast(Issue.rejected_by_ids, JSONB).contains([str(worker_id)])
        count = await self.session.scalar(
            select(func.count()).where(refused, Issue.updated_at >= since, *_live())
        )
        return int(count or 0)

    async def count_finished_by(
        self, worker_id: uuid.UUID, since: datetime, column: Any, *, by_resolution: bool
    ) -> dict[Any, int]:
        """Finished live tasks per value of ``column``; dated by resolution or by creation."""
        date_column = Issue.resolved_at if by_resolution else Issue.created_at
        rows = await self.session.execute(
            select(column, func.count())
            .where(
                Issue.assigned_worker_id == worker_id,
                Issue.status.in_(FINISHED_ISSUE_STATUSES),
                date_column >= since,
                *_live(),
            )
            .group_by(column)
            .order_by(column)
        )
        return {key: int(count) for key, count in rows.all()}

    async def list_candidates(
        self,
        admin: User,
        *,
        district_id: Optional[uuid.UUID],
        excluded_ids: Sequence[uuid.UUID],
    ) -> Sequence[User]:
        """Active workers in the admin's area, and in the issue's district when it has one."""
        statement = self._select_in_scope(admin).where(User.is_active.is_(True))
        if district_id is not None:
            statement = statement.where(user_in_area(district_id=district_id))
        if excluded_ids:
            statement = statement.where(User.id.not_in(excluded_ids))
        rows = await self.session.scalars(statement)
        return rows.all()

    async def count_open_tasks(self, worker_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, int]:
        if not worker_ids:
            return {}
        rows = await self.session.execute(
            select(Issue.assigned_worker_id, func.count())
            .where(
                Issue.assigned_worker_id.in_(worker_ids),
                Issue.status.in_(ACTIVE_TASK_STATUSES),
                *_live(),
            )
            .group_by(Issue.assigned_worker_id)
        )
        return {worker_id: int(count) for worker_id, count in rows.all() if worker_id is not None}

    async def list_shifts(
        self, worker_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, list[tuple[int, str, str]]]:
        if not worker_ids:
            return {}
        rows = await self.session.scalars(
            select(WorkerShift).where(
                WorkerShift.worker_id.in_(worker_ids), WorkerShift.is_active.is_(True)
            )
        )
        shifts: dict[uuid.UUID, list[tuple[int, str, str]]] = {}
        for shift in rows.all():
            shifts.setdefault(shift.worker_id, []).append(
                (shift.day_of_week, shift.start_time, shift.end_time)
            )
        return shifts

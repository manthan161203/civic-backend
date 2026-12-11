"""Issues as an admin works them: listed and changed only inside the admin's area. Never commits."""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import Select, func, select, update

from app.constants.enums import IssueStatus
from app.constants.issues import AI_LOW_CONFIDENCE, AI_POOR_RESOLUTION_QUALITY
from app.models.issue_model import Issue
from app.models.location_model import District, Taluka, Ward
from app.models.user_model import User
from app.repositories.base_repository import BaseRepository
from app.repositories.issue_repository import matches_search_text, select_issues_with_people
from app.repositories.worker_task_repository import ACTIVE_TASK_STATUSES
from app.services.issue_access_service import restrict_to_listable_issues


@dataclass(frozen=True)
class AdminIssueFilters:
    status: Optional[str] = None
    issue_type: Optional[str] = None
    ward: Optional[str] = None
    severity: Optional[str] = None
    priority: Optional[str] = None
    department: Optional[str] = None
    is_escalated: Optional[bool] = None
    is_blocked: Optional[bool] = None
    ai_flag: Optional[str] = None
    search: Optional[str] = None


def _apply_filters(statement: Select[Any], filters: AdminIssueFilters) -> Select[Any]:
    exact = {
        Issue.status: filters.status,
        Issue.issue_type: filters.issue_type,
        Issue.ward: filters.ward,
        Issue.severity: filters.severity,
        Issue.priority: filters.priority,
        Issue.department: filters.department,
        Issue.is_escalated: filters.is_escalated,
        Issue.is_blocked: filters.is_blocked,
    }
    for column, value in exact.items():
        if value is not None:
            statement = statement.where(column == value)
    if filters.search and filters.search.strip():
        statement = statement.where(matches_search_text(filters.search.strip()))
    if filters.ai_flag == "low_confidence":
        statement = statement.where(
            Issue.ai_confidence.is_not(None), Issue.ai_confidence < AI_LOW_CONFIDENCE
        )
    elif filters.ai_flag == "poor_resolution":
        statement = statement.where(Issue.ai_resolution_quality == AI_POOR_RESOLUTION_QUALITY)
    return statement


class AdminIssueRepository(BaseRepository[Issue]):
    model = Issue

    def select_in_scope(self, admin: User, filters: AdminIssueFilters) -> Select[Any]:
        """Live issues inside the admin's area, newest first."""
        statement = restrict_to_listable_issues(select_issues_with_people(), admin)
        return _apply_filters(statement, filters).order_by(Issue.created_at.desc(), Issue.id.desc())

    def select_blocked_in_scope(self, admin: User) -> Select[Any]:
        """Blocked live issues inside the admin's area, blocked longest first."""
        statement = restrict_to_listable_issues(select_issues_with_people(), admin)
        return statement.where(Issue.is_blocked.is_(True)).order_by(
            Issue.blocked_at.asc().nullslast(), Issue.id
        )

    async def lock_live_in_scope(
        self, admin: User, issue_ids: Sequence[uuid.UUID]
    ) -> Sequence[Issue]:
        """The live issues among ``issue_ids`` inside the admin's area, row-locked in id order
        so two bulk actions over the same issues cannot deadlock."""
        in_scope_ids = restrict_to_listable_issues(select(Issue.id), admin)
        rows = await self.session.scalars(
            select(Issue)
            .where(Issue.id.in_(issue_ids), Issue.id.in_(in_scope_ids.scalar_subquery()))
            .order_by(Issue.id)
            .with_for_update(of=Issue)
            .execution_options(populate_existing=True)
        )
        return rows.all()

    def _select_waiting_in_scope(self, admin: User, selected: Any) -> Select[Any]:
        return restrict_to_listable_issues(select(selected), admin).where(
            Issue.status == IssueStatus.OPEN, Issue.assigned_worker_id.is_(None)
        )

    async def list_waiting_ids_in_scope(self, admin: User, limit: int) -> list[uuid.UUID]:
        """Open, unassigned live issues in the admin's area: escalated first, then oldest."""
        rows = await self.session.scalars(
            self._select_waiting_in_scope(admin, Issue.id)
            .order_by(Issue.is_escalated.desc(), Issue.created_at.asc(), Issue.id)
            .limit(limit)
        )
        return list(rows.all())

    async def count_waiting_in_scope(self, admin: User) -> int:
        count = await self.session.scalar(
            self._select_waiting_in_scope(admin, func.count(Issue.id))
        )
        return int(count or 0)

    def select_for_export(
        self, admin: User, filters: AdminIssueFilters, *, since: datetime
    ) -> Select[Any]:
        """Live issues in the admin's area reported since ``since``, newest first, with the
        issue list's filters: the export took only status, type and ward, so it held issues
        the filtered list did not show."""
        statement = restrict_to_listable_issues(select(Issue), admin).where(
            Issue.created_at >= since
        )
        return _apply_filters(statement, filters).order_by(Issue.created_at.desc(), Issue.id.desc())

    async def find_in_scope(self, admin: User, issue_id: uuid.UUID) -> Optional[Issue]:
        """One live issue inside the admin's area, with its people; None when outside it."""
        statement = restrict_to_listable_issues(select_issues_with_people(), admin)
        return await self.session.scalar(statement.where(Issue.id == issue_id))

    async def count_active_tasks(self, worker_id: uuid.UUID) -> int:
        count = await self.session.scalar(
            select(func.count(Issue.id)).where(
                Issue.assigned_worker_id == worker_id,
                Issue.status.in_(ACTIVE_TASK_STATUSES),
                Issue.is_deleted.is_(False),
            )
        )
        return int(count or 0)

    async def unblock_many(
        self,
        admin: User,
        issue_ids: Sequence[uuid.UUID],
        *,
        note: str,
        resolved_by: str,
        now: datetime,
    ) -> list[tuple[uuid.UUID, Optional[uuid.UUID]]]:
        """Unblock, in one statement, the blocked live issues among ``issue_ids`` inside the
        admin's area; (issue id, assigned worker id) for each one unblocked."""
        in_scope_ids = restrict_to_listable_issues(select(Issue.id), admin)
        rows = await self.session.execute(
            update(Issue)
            .where(
                Issue.id.in_(issue_ids),
                Issue.id.in_(in_scope_ids.scalar_subquery()),
                Issue.is_blocked.is_(True),
            )
            .values(
                is_blocked=False,
                unblocked_at=now,
                unblocked_by_id=admin.id,
                admin_unblock_note=note,
                block_resolved_by=resolved_by,
            )
            .returning(Issue.id, Issue.assigned_worker_id)
            .execution_options(synchronize_session=False)
        )
        return [(issue_id, worker_id) for issue_id, worker_id in rows.all()]

    async def find_place_names(
        self,
        *,
        district_id: Optional[uuid.UUID],
        taluka_id: Optional[uuid.UUID],
        ward_id: Optional[uuid.UUID],
    ) -> tuple[Optional[Ward], Optional[Taluka], Optional[District]]:
        """The admin's ward, taluka and district, each filled in from the one below it."""
        ward = await self.session.get(Ward, ward_id) if ward_id else None
        taluka_id = taluka_id or (ward.taluka_id if ward else None)
        taluka = await self.session.get(Taluka, taluka_id) if taluka_id else None
        district_id = district_id or (taluka.district_id if taluka else None)
        district = await self.session.get(District, district_id) if district_id else None
        return ward, taluka, district

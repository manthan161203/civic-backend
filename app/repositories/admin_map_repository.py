"""Issues as points on the admin map. Never commits."""

from collections.abc import Sequence
from datetime import datetime
from typing import Optional

from sqlalchemy import or_, select

from app.constants.issues import FINISHED_ISSUE_STATUSES
from app.models.issue_model import Issue
from app.models.user_model import User
from app.repositories.base_repository import BaseRepository
from app.services.issue_access_service import restrict_to_listable_issues


class AdminMapRepository(BaseRepository[Issue]):
    model = Issue

    async def list_unfinished(
        self, admin: User, *, issue_type: Optional[str], is_sos: bool = False, limit: int
    ) -> Sequence[Issue]:
        """Live, unfinished issues in the admin's area, newest first."""
        statement = restrict_to_listable_issues(select(Issue), admin).where(
            Issue.status.not_in(FINISHED_ISSUE_STATUSES)
        )
        if issue_type is not None:
            statement = statement.where(Issue.issue_type == issue_type)
        if is_sos:
            statement = statement.where(Issue.is_sos.is_(True))
        rows = await self.session.scalars(
            statement.order_by(Issue.created_at.desc(), Issue.id.desc()).limit(limit)
        )
        return rows.all()

    async def list_open_during(
        self,
        admin: User,
        *,
        opened_before: datetime,
        still_open_at: datetime,
        issue_type: Optional[str],
        limit: int,
    ) -> Sequence[Issue]:
        """Live issues in the admin's area reported before ``opened_before`` and not resolved
        before ``still_open_at``: every issue some snapshot in that window can show."""
        statement = restrict_to_listable_issues(select(Issue), admin).where(
            Issue.created_at < opened_before,
            or_(Issue.resolved_at.is_(None), Issue.resolved_at >= still_open_at),
        )
        if issue_type is not None:
            statement = statement.where(Issue.issue_type == issue_type)
        rows = await self.session.scalars(
            statement.order_by(Issue.created_at, Issue.id).limit(limit)
        )
        return rows.all()

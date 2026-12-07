"""Issues as the public sees them. Never commits."""

from collections.abc import Sequence
from typing import Optional

from sqlalchemy import select

from app.constants.enums import IssueStatus
from app.models.issue_model import Issue
from app.repositories.base_repository import BaseRepository
from app.utils.geo_math import BoundingBox


class PublicRepository(BaseRepository[Issue]):
    model = Issue

    async def list_map_issues(
        self,
        *,
        box: Optional[BoundingBox],
        issue_type: Optional[str],
        status: Optional[IssueStatus],
        limit: int,
    ) -> Sequence[Issue]:
        """Live issues that are not closed, newest first, optionally inside ``box``."""
        statement = select(Issue).where(
            Issue.is_deleted.is_(False), Issue.status != IssueStatus.CLOSED
        )
        if box is not None:
            statement = statement.where(
                Issue.latitude.between(box.min_latitude, box.max_latitude),
                Issue.longitude.between(box.min_longitude, box.max_longitude),
            )
        if issue_type is not None:
            statement = statement.where(Issue.issue_type == issue_type)
        if status is not None:
            statement = statement.where(Issue.status == status)
        rows = await self.session.scalars(
            statement.order_by(Issue.created_at.desc(), Issue.id.desc()).limit(limit)
        )
        return rows.all()

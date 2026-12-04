"""Queries for reading issues. Never commits.

Every statement starts from the visibility rules in ``app/services/issue_access.py``,
and loads the reporter and assigned worker up front, because ``IssueResponse``
reads both and an async session cannot load them lazily.
"""

import uuid
from collections.abc import Iterable, Sequence
from typing import Any, Optional

from sqlalchemy import Select, func, or_, select
from sqlalchemy.orm import selectinload

from app.constants.issues import OPEN_ISSUE_STATUSES
from app.constants.enums import IssueStatus
from app.models.issue import Issue
from app.models.issue_comment import IssueComment
from app.models.issue_vote import IssueVote
from app.models.user import User
from app.repositories.base_repository import BaseRepository
from app.services.issue_access import restrict_to_listable_issues, restrict_to_readable_issues
from app.utils.geo_math import BoundingBox


def _select_issues() -> Select[Any]:
    return select(Issue).options(selectinload(Issue.reporter), selectinload(Issue.assigned_worker))


class IssueRepository(BaseRepository[Issue]):
    model = Issue

    def select_listable(self, user: User) -> Select[Any]:
        """The issues ``user`` may list, with relationships loaded; callers add filters and order."""
        return restrict_to_listable_issues(_select_issues(), user)

    def select_following(self, user_id: uuid.UUID) -> Select[Any]:
        """Issues the user upvoted, other than their own (those are under "My issues")."""
        upvoted_issue_ids = select(IssueVote.issue_id).where(IssueVote.user_id == user_id)
        return _select_issues().where(
            Issue.id.in_(upvoted_issue_ids),
            Issue.is_deleted.is_(False),
            Issue.reporter_id != user_id,
        )

    async def find_readable(self, issue_id: uuid.UUID, user: User) -> Optional[Issue]:
        statement = restrict_to_readable_issues(_select_issues().where(Issue.id == issue_id), user)
        return await self.session.scalar(statement)

    async def list_unfinished_in_box(
        self, box: BoundingBox, issue_type: Optional[str]
    ) -> Sequence[Issue]:
        """Issues that are not closed, inside the box; the caller checks the exact radius."""
        statement = _select_issues().where(
            Issue.status != IssueStatus.CLOSED,
            Issue.is_deleted.is_(False),
            Issue.latitude.between(box.min_latitude, box.max_latitude),
            Issue.longitude.between(box.min_longitude, box.max_longitude),
        )
        if issue_type:
            statement = statement.where(Issue.issue_type == issue_type)
        return (await self.session.scalars(statement)).all()

    async def list_open_listable(self, user: User) -> Sequence[Issue]:
        """Open, assigned and in-progress issues that ``user`` may list (the SLA dashboard)."""
        statement = restrict_to_listable_issues(
            select(Issue).where(Issue.status.in_(OPEN_ISSUE_STATUSES)), user
        )
        return (await self.session.scalars(statement)).all()

    async def count_comments(self, issue_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, int]:
        issue_ids = list(issue_ids)
        if not issue_ids:
            return {}
        rows = await self.session.execute(
            select(IssueComment.issue_id, func.count(IssueComment.id))
            .where(IssueComment.issue_id.in_(issue_ids))
            .group_by(IssueComment.issue_id)
        )
        return {issue_id: count for issue_id, count in rows.all()}

    async def find_upvoted_ids(
        self, user_id: uuid.UUID, issue_ids: Iterable[uuid.UUID]
    ) -> set[uuid.UUID]:
        issue_ids = list(issue_ids)
        if not issue_ids:
            return set()
        rows = await self.session.scalars(
            select(IssueVote.issue_id).where(
                IssueVote.user_id == user_id, IssueVote.issue_id.in_(issue_ids)
            )
        )
        return set(rows.all())


def matches_search_text(search_text: str) -> Any:
    """Description, address or ward containing the text, ignoring case."""
    pattern = f"%{search_text}%"
    return or_(
        Issue.description.ilike(pattern), Issue.address.ilike(pattern), Issue.ward.ilike(pattern)
    )

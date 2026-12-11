"""Queries for reading issues. Never commits.

Every statement starts from the visibility rules in ``app/services/issue_access_service.py``,
and loads the reporter and assigned worker up front, because ``IssueResponse``
reads both and an async session cannot load them lazily.
"""

import math
import uuid
from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import ScalarResult, Select, case, func, or_, select
from sqlalchemy.orm import selectinload

from app.constants.issues import OPEN_ISSUE_STATUSES
from app.constants.enums import IssueStatus
from app.constants.sla import DEFAULT_SLA_HOURS, SLA_HOURS_BY_PRIORITY
from app.models.issue_model import Issue
from app.models.issue_comment_model import IssueComment
from app.models.issue_vote_model import IssueVote
from app.models.user_model import User
from app.repositories.base_repository import AnySelect, BaseRepository
from app.services.issue_access_service import (
    restrict_to_listable_issues,
    restrict_to_readable_issues,
)
from app.utils.geo_math import BoundingBox, bounding_box, haversine_meters

DUPLICATE_RADIUS_METERS = 50


def select_issues_with_people() -> Select[Any]:
    """Issues with the reporter and assigned worker loaded, as ``IssueResponse`` needs."""
    return select(Issue).options(selectinload(Issue.reporter), selectinload(Issue.assigned_worker))


def sla_deadline() -> Any:
    """``created_at`` plus the SLA hours of the issue's priority, as a SQL expression.

    The hours are the one definition in ``app/constants/sla.py`` (``sla_hours_for``).
    """
    sla_hours = case(
        *((Issue.priority == priority, hours) for priority, hours in SLA_HOURS_BY_PRIORITY.items()),
        else_=DEFAULT_SLA_HOURS,
    )
    return Issue.created_at + func.make_interval(0, 0, 0, 0, sla_hours)


class IssueRepository(BaseRepository[Issue]):
    model = Issue

    def select_listable(self, user: User) -> Select[Any]:
        """The issues ``user`` may list, with relationships loaded; callers add filters and order."""
        return restrict_to_listable_issues(select_issues_with_people(), user)

    def select_following(self, user_id: uuid.UUID) -> Select[Any]:
        """Issues the user upvoted, other than their own (those are under "My issues")."""
        upvoted_issue_ids: Select[Any] = select(IssueVote.issue_id).where(
            IssueVote.user_id == user_id
        )
        return select_issues_with_people().where(
            Issue.id.in_(upvoted_issue_ids),
            Issue.is_deleted.is_(False),
            Issue.reporter_id != user_id,
        )

    async def find_with_people(self, issue_id: uuid.UUID) -> Optional[Issue]:
        """The issue with reporter and worker freshly loaded, whatever the session already holds."""
        return await self.session.scalar(
            select_issues_with_people()
            .where(Issue.id == issue_id)
            .execution_options(populate_existing=True)
        )

    async def find_live(self, issue_id: uuid.UUID) -> Optional[Issue]:
        """The issue unless it is deleted, with no visibility rule applied (writes check their own)."""
        return await self.session.scalar(
            select_issues_with_people().where(Issue.id == issue_id, Issue.is_deleted.is_(False))
        )

    async def find_live_for_update(self, issue_id: uuid.UUID) -> Optional[Issue]:
        """The live issue, locked until the transaction ends and read fresh from the row.

        Two requests changing one issue used to read it, change it and write it back over
        each other (a worker's resolution lost under an admin's reassignment). The second
        request now waits for the first and sees what it saved.
        """
        return await self.session.scalar(
            select_issues_with_people()
            .where(Issue.id == issue_id, Issue.is_deleted.is_(False))
            .with_for_update(of=Issue)
            .execution_options(populate_existing=True)
        )

    async def is_within_admin_scope(self, issue_id: uuid.UUID, admin: User) -> bool:
        statement = restrict_to_readable_issues(select(Issue.id).where(Issue.id == issue_id), admin)
        return await self.session.scalar(statement) is not None

    async def count_reported_since(self, reporter_id: uuid.UUID, since: datetime) -> int:
        count = await self.session.scalar(
            select(func.count(Issue.id)).where(
                Issue.reporter_id == reporter_id,
                Issue.created_at >= since,
                Issue.is_deleted.is_(False),
            )
        )
        return int(count or 0)

    async def find_duplicate_nearby(
        self, issue_type: str, latitude: float, longitude: float, since: datetime
    ) -> Optional[Issue]:
        """An open issue of the same type reported within 50 m since ``since``."""
        box = bounding_box(latitude, longitude, DUPLICATE_RADIUS_METERS / 1000)
        candidates = await self.session.scalars(
            select(Issue).where(
                Issue.issue_type == issue_type,
                Issue.status.in_(OPEN_ISSUE_STATUSES),
                Issue.created_at >= since,
                Issue.is_duplicate.is_(False),
                Issue.is_deleted.is_(False),
                Issue.latitude.between(box.min_latitude, box.max_latitude),
                Issue.longitude.between(box.min_longitude, box.max_longitude),
            )
        )
        for candidate in candidates:
            if (
                haversine_meters(latitude, longitude, candidate.latitude, candidate.longitude)
                <= DUPLICATE_RADIUS_METERS
            ):
                return candidate
        return None

    async def list_embedded_near(
        self, latitude: float, longitude: float, since: datetime, *, excluding_id: uuid.UUID
    ) -> list[tuple[uuid.UUID, list[float]]]:
        """(id, description embedding) of the open, original, live issues of any type reported
        within 50 m since ``since`` that have an embedding."""
        box = bounding_box(latitude, longitude, DUPLICATE_RADIUS_METERS / 1000)
        rows = await self.session.execute(
            select(Issue.id, Issue.latitude, Issue.longitude, Issue.description_embedding).where(
                Issue.id != excluding_id,
                Issue.description_embedding.is_not(None),
                Issue.status.in_(OPEN_ISSUE_STATUSES),
                Issue.created_at >= since,
                Issue.is_duplicate.is_(False),
                Issue.is_deleted.is_(False),
                Issue.latitude.between(box.min_latitude, box.max_latitude),
                Issue.longitude.between(box.min_longitude, box.max_longitude),
            )
        )
        return [
            (issue_id, list(embedding or []))
            for issue_id, issue_latitude, issue_longitude, embedding in rows.all()
            if haversine_meters(latitude, longitude, issue_latitude, issue_longitude)
            <= DUPLICATE_RADIUS_METERS
        ]

    async def find_recent_in_same_ward(
        self,
        issue_type: str,
        since: datetime,
        *,
        ward_id: Optional[uuid.UUID],
        ward_name: Optional[str],
    ) -> Optional[Issue]:
        """An issue of the same type in the same ward since ``since`` that is not closed."""
        if ward_id is None and not ward_name:
            return None
        statement = select(Issue).where(
            Issue.issue_type == issue_type,
            Issue.is_deleted.is_(False),
            Issue.created_at >= since,
            Issue.status != IssueStatus.CLOSED,
        )
        statement = (
            statement.where(Issue.ward_id == ward_id)
            if ward_id
            else statement.where(Issue.ward == ward_name)
        )
        return await self.session.scalar(statement.limit(1))

    async def find_readable(self, issue_id: uuid.UUID, user: User) -> Optional[Issue]:
        statement = restrict_to_readable_issues(
            select_issues_with_people().where(Issue.id == issue_id), user
        )
        return await self.session.scalar(statement)

    async def list_unfinished_in_box(
        self,
        box: BoundingBox,
        issue_type: Optional[str],
        *,
        near_latitude: float,
        near_longitude: float,
        limit: int,
    ) -> Sequence[Issue]:
        """At most ``limit`` issues that are not closed inside the box, roughly nearest first;
        the caller checks the exact radius. Unbounded, a busy area returned every issue."""
        # Squared degrees, with longitude shrunk by the latitude: enough to order by distance.
        longitude_scale = math.cos(math.radians(near_latitude))
        rough_distance = func.pow(Issue.latitude - near_latitude, 2) + func.pow(
            (Issue.longitude - near_longitude) * longitude_scale, 2
        )
        statement = (
            select_issues_with_people()
            .where(
                Issue.status != IssueStatus.CLOSED,
                Issue.is_deleted.is_(False),
                Issue.latitude.between(box.min_latitude, box.max_latitude),
                Issue.longitude.between(box.min_longitude, box.max_longitude),
            )
            .order_by(rough_distance)
            .limit(limit)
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

    async def count_resolved_by_priority(
        self, user: User, since: datetime
    ) -> dict[str, tuple[int, int]]:
        """Issues ``user`` may list that were resolved since ``since``, per priority:
        (resolved, resolved within their SLA). A resolution on time is one whose
        ``resolved_at`` is no later than ``created_at`` plus the priority's SLA hours."""
        deadline = sla_deadline()
        statement = restrict_to_listable_issues(
            select(
                Issue.priority,
                func.count(Issue.id),
                func.count(Issue.id).filter(Issue.resolved_at <= deadline),
            ).where(Issue.resolved_at.is_not(None), Issue.resolved_at >= since),
            user,
        ).group_by(Issue.priority)
        rows = await self.session.execute(statement)
        return {priority: (resolved, on_time) for priority, resolved, on_time in rows.all()}

    async def count_comments(
        self, issue_ids: Iterable[uuid.UUID], *, include_internal: bool
    ) -> dict[uuid.UUID, int]:
        """Comments per issue, counting internal notes only for a reader who may see them."""
        issue_ids = list(issue_ids)
        if not issue_ids:
            return {}
        statement: AnySelect = select(IssueComment.issue_id, func.count(IssueComment.id)).where(
            IssueComment.issue_id.in_(issue_ids)
        )
        if not include_internal:
            statement = statement.where(IssueComment.is_internal.is_(False))
        rows = await self.session.execute(statement.group_by(IssueComment.issue_id))
        return {issue_id: count for issue_id, count in rows.all()}

    async def find_upvoted_ids(
        self, user_id: uuid.UUID, issue_ids: Iterable[uuid.UUID]
    ) -> set[uuid.UUID]:
        issue_ids = list(issue_ids)
        if not issue_ids:
            return set()
        rows: ScalarResult[Any] = await self.session.scalars(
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

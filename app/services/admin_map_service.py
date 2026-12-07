"""The admin map: unfinished issues as heatmap points, snapshots over time, and active SOS.

- Every read is limited to live issues in the admin's area and capped; the heatmap and the
  time machine loaded every matching issue, and the time machine also loaded every issue
  resolved before its range began.
- The SOS banner answered 500 whenever an SOS was active (it subtracted a naive time from an
  aware one).
- A malformed date is a 422 (it was a 500); a range over 90 days or ending before it starts
  is a 400.
- A time-machine snapshot shows the issues open at the end of its day (UTC); it used the
  start of the day, so issues reported that day were missing from it.
"""

from datetime import UTC, date, datetime, time, timedelta
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import IssueSeverity
from app.core.exceptions import InvalidRequestError
from app.core.logger import get_logger
from app.core.time import now_utc
from app.models.issue_model import Issue
from app.models.user_model import User
from app.repositories.admin_map_repository import AdminMapRepository
from app.schemas.admin_map_schemas import (
    HeatmapPoint,
    HeatmapResponse,
    SosIssueResponse,
    TimeMachinePoint,
    TimeMachineResponse,
    TimeMachineSnapshot,
)

logger = get_logger(__name__)

HEATMAP_MAX_POINTS = 5_000
TIME_MACHINE_MAX_ISSUES = 5_000
TIME_MACHINE_MAX_RANGE_DAYS = 90
SOS_MAX_ISSUES = 200
SHORT_ID_LENGTH = 8
SECONDS_PER_MINUTE = 60
SEVERITY_WEIGHTS = {IssueSeverity.HIGH: 3, IssueSeverity.MEDIUM: 2, IssueSeverity.LOW: 1}
DEFAULT_WEIGHT = 1


def _weight(issue: Issue) -> int:
    return SEVERITY_WEIGHTS.get(issue.severity, DEFAULT_WEIGHT)  # type: ignore[call-overload]


def _end_of_day(day: date) -> datetime:
    return datetime.combine(day + timedelta(days=1), time.min, tzinfo=UTC)


async def get_heatmap(
    session: AsyncSession, admin: User, issue_type: Optional[str]
) -> HeatmapResponse:
    issues = await AdminMapRepository(session).list_unfinished(
        admin, issue_type=issue_type, limit=HEATMAP_MAX_POINTS + 1
    )
    points = [
        HeatmapPoint(
            id=issue.id,
            lat=issue.latitude,
            lng=issue.longitude,
            weight=_weight(issue),
            issue_type=issue.issue_type,
            is_sos=bool(issue.is_sos),
            address=issue.address,
            ward_name=issue.ward,
            status=issue.status,
            description=issue.description,
        )
        for issue in issues[:HEATMAP_MAX_POINTS]
    ]
    return HeatmapResponse(points=points, is_truncated=len(issues) > HEATMAP_MAX_POINTS)


async def get_time_machine(
    session: AsyncSession,
    admin: User,
    *,
    start_date: date,
    end_date: date,
    interval_days: int,
    issue_type: Optional[str],
) -> TimeMachineResponse:
    if end_date < start_date:
        raise InvalidRequestError("end_date is before start_date")
    if (end_date - start_date).days > TIME_MACHINE_MAX_RANGE_DAYS:
        raise InvalidRequestError(f"Maximum range is {TIME_MACHINE_MAX_RANGE_DAYS} days")
    issues = await AdminMapRepository(session).list_open_during(
        admin,
        opened_before=_end_of_day(end_date),
        still_open_at=_end_of_day(start_date),
        issue_type=issue_type,
        limit=TIME_MACHINE_MAX_ISSUES + 1,
    )
    is_truncated = len(issues) > TIME_MACHINE_MAX_ISSUES
    issues = issues[:TIME_MACHINE_MAX_ISSUES]
    snapshots: list[TimeMachineSnapshot] = []
    day = start_date
    while day <= end_date:
        moment = _end_of_day(day)
        points = [
            TimeMachinePoint(
                id=issue.id,
                lat=issue.latitude,
                lng=issue.longitude,
                weight=_weight(issue),
                issue_type=issue.issue_type,
                status=issue.status,
            )
            for issue in issues
            if issue.created_at < moment
            and (issue.resolved_at is None or issue.resolved_at >= moment)
        ]
        snapshots.append(TimeMachineSnapshot(date=day, active_count=len(points), points=points))
        day += timedelta(days=interval_days)
    return TimeMachineResponse(snapshots=snapshots, is_truncated=is_truncated)


async def list_active_sos(session: AsyncSession, admin: User) -> list[SosIssueResponse]:
    """Unfinished SOS issues in the admin's area, newest first, for the red banner."""
    issues = await AdminMapRepository(session).list_unfinished(
        admin, issue_type=None, is_sos=True, limit=SOS_MAX_ISSUES
    )
    now = now_utc()
    return [
        SosIssueResponse(
            id=issue.id,
            id_short=str(issue.id)[:SHORT_ID_LENGTH],
            issue_type=issue.issue_type,
            status=issue.status,
            address=issue.address,
            ward=issue.ward,
            latitude=issue.latitude,
            longitude=issue.longitude,
            created_at=issue.created_at,
            minutes_ago=round((now - issue.created_at).total_seconds() / SECONDS_PER_MINUTE),
        )
        for issue in issues
    ]

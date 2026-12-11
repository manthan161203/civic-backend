"""Reading issues: lists, one issue, its timeline, nearby, search, ward health and SLA.

Every read goes through the visibility rules in ``issue_access``: citizens list
their own reports and may open any issue, workers see what is assigned to them,
and admins see their jurisdiction (nothing at all if none is assigned).
"""

import uuid
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Any, Optional

from sqlalchemy import Select
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.cache import WARD_HEALTH_CACHE_SECONDS
from app.constants.enums import DECIDED_DISPUTE_STATUSES, IssuePriority, IssueStatus
from app.constants.issues import (
    FINISHED_ISSUE_STATUSES,
    NEARBY_MAX_CANDIDATES,
    NEARBY_MAX_RESULTS,
    SLA_DASHBOARD_MAX_LISTED,
)
from app.constants.sla import AT_RISK_HOURS, SLA_COMPLIANCE_WINDOW_DAYS, sla_hours_for
from app.core.exceptions import ResourceNotFoundError
from app.core.pagination import PageParams, build_page
from app.core.time import now_utc
from app.models.issue_model import Issue
from app.models.user_model import User
from app.repositories.bookmark_repository import BookmarkRepository
from app.repositories.dispute_repository import DisputeRepository
from app.repositories.issue_repository import IssueRepository, matches_search_text
from app.schemas.api_response_schemas import PageResponse
from app.schemas.issue_schemas import (
    IssueLatestDispute,
    IssueResponse,
    IssueSlaResponse,
    IssueTimelineEvent,
    SlaCompliance,
    SlaDashboardResponse,
    SlaIssueSummary,
    WardHealthResponse,
)
from app.services.issue_access_service import can_read_internal_comments, ensure_worker_may_read
from app.integrations.cache.redis_client import get_or_compute
from app.services.ward_health_service import WardStats, calculate_ward_health, find_ward_stats
from app.utils.geo_math import bounding_box, haversine_km

SECONDS_PER_HOUR = 3600
SHORT_ID_LENGTH = 8


class IssueSort:
    NEWEST = "newest"
    OLDEST = "oldest"
    MOST_UPVOTED = "most_upvoted"


@dataclass(frozen=True)
class IssueFilters:
    status: Optional[IssueStatus] = None
    priority: Optional[IssuePriority] = None
    issue_type: Optional[str] = None
    ward: Optional[str] = None


def _apply_filters(statement: Select[Any], filters: IssueFilters) -> Select[Any]:
    if filters.status:
        statement = statement.where(Issue.status == filters.status)
    if filters.priority:
        statement = statement.where(Issue.priority == filters.priority)
    if filters.issue_type:
        statement = statement.where(Issue.issue_type == filters.issue_type)
    if filters.ward:
        statement = statement.where(Issue.ward == filters.ward)
    return statement


def _order(statement: Select[Any], sort: Optional[str]) -> Select[Any]:
    if sort == IssueSort.OLDEST:
        return statement.order_by(Issue.created_at.asc(), Issue.id.desc())
    if sort == IssueSort.MOST_UPVOTED:
        return statement.order_by(
            Issue.upvote_count.desc(), Issue.created_at.desc(), Issue.id.desc()
        )
    return statement.order_by(Issue.created_at.desc(), Issue.id.desc())


async def to_issue_responses(
    repository: IssueRepository,
    issues: Sequence[Issue],
    user: User,
    *,
    is_all_upvoted: bool = False,
) -> list[IssueResponse]:
    """Responses with the comment count and whether ``user`` upvoted and bookmarked each one."""
    issue_ids = [issue.id for issue in issues]
    comment_counts = await repository.count_comments(
        issue_ids, include_internal=can_read_internal_comments(user)
    )
    upvoted_ids = (
        set(issue_ids) if is_all_upvoted else await repository.find_upvoted_ids(user.id, issue_ids)
    )
    bookmarked_ids = await BookmarkRepository(repository.session).find_bookmarked_ids(
        user.id, issue_ids
    )
    latest_disputes = await find_visible_latest_disputes(repository.session, issue_ids, user)
    is_staff = can_read_internal_comments(user)
    responses = []
    for issue in issues:
        response = IssueResponse.model_validate(issue)
        response.comment_count = comment_counts.get(issue.id, 0)
        response.user_upvoted = issue.id in upvoted_ids
        response.user_bookmarked = issue.id in bookmarked_ids
        response.latest_dispute = latest_disputes.get(issue.id)
        if not is_staff:
            # Staff only, like the internal comment the same note is kept in (B52).
            response.admin_unblock_note = None
        responses.append(response)
    return responses


async def find_visible_latest_disputes(
    session: AsyncSession, issue_ids: Sequence[uuid.UUID], user: User
) -> dict[uuid.UUID, IssueLatestDispute]:
    """The newest dispute on each issue that ``user`` may see on the issue itself.

    The citizen who filed it sees it, with the admin's note (B67: the note reached nobody);
    staff who may read the issue see it too. Other citizens, who may open any issue, do not.
    """
    disputes = await DisputeRepository(session).find_latest_for_issues(issue_ids)
    is_staff = can_read_internal_comments(user)
    return {
        issue_id: IssueLatestDispute(
            id=dispute.id,
            status=dispute.status,
            admin_notes=dispute.admin_notes,
            created_at=dispute.created_at,
            reviewed_at=(
                dispute.updated_at if dispute.status in DECIDED_DISPUTE_STATUSES else None
            ),
        )
        for issue_id, dispute in disputes.items()
        if is_staff or dispute.citizen_id == user.id
    }


# ── Lists ─────────────────────────────────────────────────────────────────────


async def list_issues(
    session: AsyncSession,
    user: User,
    filters: IssueFilters,
    page: PageParams,
    sort: Optional[str] = None,
) -> PageResponse[IssueResponse]:
    repository = IssueRepository(session)
    statement = _order(_apply_filters(repository.select_listable(user), filters), sort)
    issues, total = await repository.list_page(statement, offset=page.offset, limit=page.size)
    return build_page(await to_issue_responses(repository, issues, user), total, page)


async def list_following_issues(
    session: AsyncSession, user: User, page: PageParams
) -> PageResponse[IssueResponse]:
    repository = IssueRepository(session)
    statement = _order(repository.select_following(user.id), IssueSort.NEWEST)
    issues, total = await repository.list_page(statement, offset=page.offset, limit=page.size)
    return build_page(
        await to_issue_responses(repository, issues, user, is_all_upvoted=True), total, page
    )


async def search_issues(
    session: AsyncSession, user: User, search_text: str, filters: IssueFilters, page: PageParams
) -> PageResponse[IssueResponse]:
    """Description, address or ward containing the text, most upvoted first."""
    repository = IssueRepository(session)
    statement = _apply_filters(repository.select_listable(user), filters).where(
        matches_search_text(search_text)
    )
    statement = _order(statement, IssueSort.MOST_UPVOTED)
    issues, total = await repository.list_page(statement, offset=page.offset, limit=page.size)
    return build_page(await to_issue_responses(repository, issues, user), total, page)


async def list_nearby_issues(
    session: AsyncSession,
    user: User,
    latitude: float,
    longitude: float,
    radius_km: float,
    issue_type: Optional[str] = None,
) -> list[IssueResponse]:
    """Issues that are not closed within ``radius_km``: the public map, open to every signed-in user."""
    repository = IssueRepository(session)
    candidates = await repository.list_unfinished_in_box(
        bounding_box(latitude, longitude, radius_km),
        issue_type,
        near_latitude=latitude,
        near_longitude=longitude,
        limit=NEARBY_MAX_CANDIDATES,
    )
    distances = {
        issue.id: haversine_km(latitude, longitude, issue.latitude, issue.longitude)
        for issue in candidates
    }
    nearby = sorted(
        (issue for issue in candidates if distances[issue.id] <= radius_km),
        key=lambda issue: distances[issue.id],
    )[:NEARBY_MAX_RESULTS]
    return await to_issue_responses(repository, nearby, user)


# ── One issue ─────────────────────────────────────────────────────────────────


async def get_readable_issue(session: AsyncSession, issue_id: uuid.UUID, user: User) -> Issue:
    """The issue, if ``user`` may read it. 404 when missing or outside an admin's scope; 403 for a worker it is not assigned to."""
    issue = await IssueRepository(session).find_readable(issue_id, user)
    if issue is None:
        raise ResourceNotFoundError("Issue", issue_id)
    ensure_worker_may_read(issue, user)
    return issue


async def get_issue(session: AsyncSession, issue_id: uuid.UUID, user: User) -> IssueResponse:
    issue = await get_readable_issue(session, issue_id, user)
    [response] = await to_issue_responses(IssueRepository(session), [issue], user)
    return response


async def get_issue_timeline(
    session: AsyncSession, issue_id: uuid.UUID, user: User
) -> list[IssueTimelineEvent]:
    """The issue's steps, oldest first, from its timestamps (there is no event table).

    Each step reads its own timestamp. They all used ``updated_at``, which every later
    change moves, so after a resolution every step showed the resolution time. A step
    whose time was never recorded (issues from before ``started_at``) has no time.
    """
    issue = await get_readable_issue(session, issue_id, user)
    events = [IssueTimelineEvent(event="reported", label="Issue reported", at=issue.created_at)]
    if issue.assigned_worker_id:
        events.append(
            IssueTimelineEvent(event="assigned", label="Assigned to a worker", at=issue.assigned_at)
        )
    if issue.status in (IssueStatus.IN_PROGRESS, *FINISHED_ISSUE_STATUSES):
        events.append(
            IssueTimelineEvent(
                event="in_progress", label="Worker started working", at=issue.started_at
            )
        )
    if issue.is_escalated and issue.escalated_at:
        events.append(
            IssueTimelineEvent(event="escalated", label="Issue escalated", at=issue.escalated_at)
        )
    if issue.blocked_at:
        events.append(
            IssueTimelineEvent(
                event="blocked", label=f"Blocked: {issue.blocked_reason}", at=issue.blocked_at
            )
        )
    if issue.unblocked_at:
        events.append(
            IssueTimelineEvent(event="unblocked", label="Unblocked", at=issue.unblocked_at)
        )
    if issue.status in FINISHED_ISSUE_STATUSES and issue.resolved_at:
        events.append(
            IssueTimelineEvent(event="resolved", label="Issue resolved", at=issue.resolved_at)
        )
    # A step with no time keeps its place after the step before it.
    sort_times: list[datetime] = []
    for event in events:
        sort_times.append(event.at or (sort_times[-1] if sort_times else issue.created_at))
    # sorted() is stable, so steps at the same time keep their logical order.
    ordered = sorted(zip(sort_times, events, strict=True), key=lambda row: row[0])
    return [event for _, event in ordered]


# ── Ward health ───────────────────────────────────────────────────────────────


async def get_ward_health(
    session: AsyncSession, ward_name: str, *, days: int
) -> WardHealthResponse:
    """The ward's health score. The stats behind it are cached for a minute in Redis: every
    citizen's home screen asks for them, and they change slowly."""

    async def compute_stats() -> dict:
        return asdict(await find_ward_stats(session, ward_name, days=days))

    stats = WardStats(
        **await get_or_compute(
            f"ward-health:{ward_name}:{days}", WARD_HEALTH_CACHE_SECONDS, compute_stats
        )
    )
    health = calculate_ward_health(stats)
    return WardHealthResponse(
        ward=ward_name,
        window_days=days,
        score=health.score,
        handling_score=health.handling_score,
        resolution_rate=health.resolution_rate,
        speed_score=health.speed_score,
        rating_score=health.rating_score,
        total_issues=stats.total_issues,
        open_issues=stats.open_issues,
        open_overdue_issues=stats.open_overdue_issues,
        resolved_issues=stats.resolved_issues,
        avg_resolution_hours=(
            round(stats.average_resolution_hours, 1)
            if stats.average_resolution_hours is not None
            else None
        ),
        avg_citizen_rating=round(stats.average_rating, 2)
        if stats.average_rating is not None
        else None,
    )


# ── SLA ───────────────────────────────────────────────────────────────────────


def _hours_between(start: datetime, end: datetime) -> float:
    return (end - start).total_seconds() / SECONDS_PER_HOUR


def summarize_sla(issue: Issue, now: datetime) -> SlaIssueSummary:
    sla_hours = sla_hours_for(issue.priority)
    deadline = issue.created_at + timedelta(hours=sla_hours)
    return SlaIssueSummary(
        id=issue.id,
        id_short=str(issue.id)[:SHORT_ID_LENGTH],
        issue_type=issue.issue_type,
        priority=issue.priority,
        status=issue.status,
        ward=issue.ward,
        created_at=issue.created_at,
        sla_hours=sla_hours,
        hours_remaining=round(_hours_between(now, deadline), 1),
        is_escalated=issue.is_escalated,
        escalated_at=issue.escalated_at,
    )


async def get_sla_dashboard(session: AsyncSession, admin: User) -> SlaDashboardResponse:
    """Escalated and at-risk open issues, and SLA compliance by priority, in the admin's scope.

    Compliance is "resolved within SLA": issues resolved in the last
    ``SLA_COMPLIANCE_WINDOW_DAYS`` days, on time or late. An open issue has not been
    resolved at all, so it is never counted as compliant; open issues are reported apart,
    as on track or overdue.
    """
    now = now_utc()
    repository = IssueRepository(session)
    open_issues = await repository.list_open_listable(admin)
    summaries = [summarize_sla(issue, now) for issue in open_issues]
    escalated = sorted((s for s in summaries if s.is_escalated), key=lambda s: s.created_at)
    at_risk = sorted(
        (s for s in summaries if not s.is_escalated and s.hours_remaining < AT_RISK_HOURS),
        key=lambda s: s.hours_remaining,
    )
    resolved_by_priority = await repository.count_resolved_by_priority(
        admin, now - timedelta(days=SLA_COMPLIANCE_WINDOW_DAYS)
    )
    compliance: dict[str, SlaCompliance] = {}
    for priority in IssuePriority:
        resolved, on_time = resolved_by_priority.get(priority.value, (0, 0))
        if not resolved:
            continue
        compliance[priority.value] = SlaCompliance(
            total=resolved,
            compliant=on_time,
            violated=resolved - on_time,
            compliance_rate=round(on_time / resolved * 100, 1),
        )
    open_overdue = sum(1 for s in summaries if s.hours_remaining < 0)
    return SlaDashboardResponse(
        escalated_count=len(escalated),
        escalated_issues=escalated[:SLA_DASHBOARD_MAX_LISTED],
        at_risk_count=len(at_risk),
        at_risk_issues=at_risk[:SLA_DASHBOARD_MAX_LISTED],
        compliance_by_priority=compliance,
        compliance_period_days=SLA_COMPLIANCE_WINDOW_DAYS,
        open_on_track=len(summaries) - open_overdue,
        open_overdue=open_overdue,
        updated_at=now,
    )


async def get_issue_sla(
    session: AsyncSession, issue_id: uuid.UUID, admin: User
) -> IssueSlaResponse:
    issue = await get_readable_issue(session, issue_id, admin)
    now = now_utc()
    sla_hours = sla_hours_for(issue.priority)
    deadline = issue.created_at + timedelta(hours=sla_hours)
    is_breached = now > deadline
    escalation_reason = ""
    if issue.is_escalated and is_breached:
        escalation_reason = (
            f"SLA violated by {round(_hours_between(deadline, now), 1)}h ({sla_hours}h threshold)"
        )
    return IssueSlaResponse(
        issue_id=issue.id,
        priority=issue.priority,
        status=issue.status,
        created_at=issue.created_at,
        sla_hours=sla_hours,
        time_elapsed_hours=round(_hours_between(issue.created_at, now), 1),
        time_remaining_hours=round(_hours_between(now, deadline), 1),
        sla_breach=is_breached,
        is_escalated=issue.is_escalated,
        escalated_at=issue.escalated_at,
        escalation_reason=escalation_reason,
    )

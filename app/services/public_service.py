"""The ward health leaderboard and the issue map, for anyone without signing in.

- The leaderboard ranks wards by ``ward_health_service``'s one formula over one shared
  aggregation, cached for a minute because it is public.
- The map shows no reporter and only a short id. A centre needs both ``lat`` and ``lng``
  (one alone was ignored), and the radius must be positive (a negative one was accepted).
"""

from typing import Any, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.cache import PUBLIC_LEADERBOARD_CACHE_SECONDS
from app.constants.enums import IssueStatus
from app.core.exceptions import InvalidRequestError
from app.integrations.cache.redis_client import get_or_compute
from app.repositories.public_repository import PublicRepository
from app.schemas.public_schemas import PublicIssueMarker, WardLeaderboardEntry
from app.services.ward_health_service import calculate_ward_health, list_ward_stats
from app.utils.geo_math import bounding_box

# Fewer issues than this and a ward's score says more about chance than about the ward.
LEADERBOARD_MIN_ISSUES = 3
SHORT_ID_LENGTH = 8


async def _rank_wards(session: AsyncSession, *, limit: int, days: int) -> list[dict[str, Any]]:
    scored: list[dict[str, Any]] = []
    for ward, stats in await list_ward_stats(session, days=days, min_issues=LEADERBOARD_MIN_ISSUES):
        health = calculate_ward_health(stats)
        scored.append(
            {
                "ward": ward,
                "score": health.score,
                "handling_score": health.handling_score,
                "total_issues": stats.total_issues,
                "resolved_issues": stats.resolved_issues,
                "resolution_rate": health.resolution_rate,
                "avg_resolve_hours": round(stats.average_resolution_hours, 1)
                if stats.average_resolution_hours is not None
                else None,
                "speed_score": health.speed_score,
                "avg_rating": round(stats.average_rating, 2)
                if stats.average_rating is not None
                else None,
                "rating_score": health.rating_score,
            }
        )
    scored.sort(key=lambda entry: (-entry["score"], entry["ward"]))
    return [{"rank": rank, **entry} for rank, entry in enumerate(scored[:limit], start=1)]


async def get_leaderboard(
    session: AsyncSession, *, limit: int, days: int
) -> list[WardLeaderboardEntry]:
    entries = await get_or_compute(
        f"public-leaderboard:{limit}:{days}",
        PUBLIC_LEADERBOARD_CACHE_SECONDS,
        lambda: _rank_wards(session, limit=limit, days=days),
    )
    return [WardLeaderboardEntry.model_validate(entry) for entry in entries]


async def list_map_markers(
    session: AsyncSession,
    *,
    lat: Optional[float],
    lng: Optional[float],
    radius_km: float,
    issue_type: Optional[str],
    status: Optional[IssueStatus],
    limit: int,
) -> list[PublicIssueMarker]:
    if (lat is None) != (lng is None):
        raise InvalidRequestError("lat and lng go together")
    box = bounding_box(lat, lng, radius_km) if lat is not None and lng is not None else None
    issues = await PublicRepository(session).list_map_issues(
        box=box, issue_type=issue_type, status=status, limit=limit
    )
    return [
        PublicIssueMarker(
            id=str(issue.id)[:SHORT_ID_LENGTH],
            issue_type=issue.issue_type,
            custom_issue_type_label=issue.custom_issue_type_label,
            severity=issue.severity,
            status=issue.status,
            latitude=issue.latitude,
            longitude=issue.longitude,
            ward=issue.ward,
            upvote_count=issue.upvote_count or 0,
            created_at=issue.created_at,
        )
        for issue in issues
    ]

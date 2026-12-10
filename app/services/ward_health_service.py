"""Ward health: one 0-100 score for how well a ward's issues get handled.

The one formula. The citizen home banner (``/issues/ward-health``) and the
public leaderboard used to compute it two different ways (50/30/20 with a 72 h
speed scale, and 40/30/30 with a 24-168 h scale), so a ward showed one score in
the app and another on the leaderboard.

    score = 40% resolution rate + 30% speed + 30% citizen rating

- resolution rate: resolved / total
- speed: average hours to resolve; 24 h or less scores 100, 168 h or more 0, linear between
- rating: average citizen rating, 1 star = 0, 5 stars = 100
A part with no data yet (nothing resolved, nothing rated) counts as a neutral 50.
"""

from dataclasses import dataclass
from datetime import timedelta
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.issues import FINISHED_ISSUE_STATUSES, OPEN_ISSUE_STATUSES
from app.core.time import now_utc
from app.models.issue_model import Issue

RESOLUTION_WEIGHT = 0.40
SPEED_WEIGHT = 0.30
RATING_WEIGHT = 0.30
FAST_RESOLUTION_HOURS = 24
SLOW_RESOLUTION_HOURS = 168
NEUTRAL_PART_SCORE = 50.0
LOWEST_RATING = 1
HIGHEST_RATING = 5
SCORE_FOR_A_WARD_WITH_NO_ISSUES = 100.0
DEFAULT_WINDOW_DAYS = 30
SECONDS_PER_HOUR = 3600


@dataclass(frozen=True)
class WardStats:
    total_issues: int
    open_issues: int
    resolved_issues: int
    average_resolution_hours: Optional[float]
    average_rating: Optional[float]


@dataclass(frozen=True)
class WardHealth:
    score: float
    resolution_rate: float
    speed_score: float
    rating_score: float


def calculate_ward_health(stats: WardStats) -> WardHealth:
    """The score and its three parts, each 0-100."""
    if stats.total_issues == 0:
        perfect = SCORE_FOR_A_WARD_WITH_NO_ISSUES
        return WardHealth(
            score=perfect, resolution_rate=perfect, speed_score=perfect, rating_score=perfect
        )
    resolution_rate = stats.resolved_issues / stats.total_issues * 100
    if stats.average_resolution_hours is None:
        speed_score = NEUTRAL_PART_SCORE
    else:
        span_hours = SLOW_RESOLUTION_HOURS - FAST_RESOLUTION_HOURS
        hours_past_fast = stats.average_resolution_hours - FAST_RESOLUTION_HOURS
        speed_score = max(0.0, min(100.0, 100 - hours_past_fast / span_hours * 100))
    if stats.average_rating is None:
        rating_score = NEUTRAL_PART_SCORE
    else:
        rating_score = (
            (stats.average_rating - LOWEST_RATING) / (HIGHEST_RATING - LOWEST_RATING) * 100
        )
    score = (
        resolution_rate * RESOLUTION_WEIGHT
        + speed_score * SPEED_WEIGHT
        + rating_score * RATING_WEIGHT
    )
    return WardHealth(
        score=round(score, 1),
        resolution_rate=round(resolution_rate, 1),
        speed_score=round(speed_score, 1),
        rating_score=round(rating_score, 1),
    )


def _stats_columns() -> tuple:
    resolution_seconds = func.extract("epoch", Issue.resolved_at) - func.extract(
        "epoch", Issue.created_at
    )
    return (
        func.count(Issue.id),
        func.count(Issue.id).filter(Issue.status.in_(OPEN_ISSUE_STATUSES)),
        func.count(Issue.id).filter(Issue.status.in_(FINISHED_ISSUE_STATUSES)),
        func.avg(resolution_seconds).filter(
            Issue.status.in_(FINISHED_ISSUE_STATUSES), Issue.resolved_at.isnot(None)
        ),
        func.avg(Issue.citizen_rating),
    )


def _to_stats(total, open_count, resolved_count, average_seconds, average_rating) -> WardStats:
    return WardStats(
        total_issues=int(total or 0),
        open_issues=int(open_count or 0),
        resolved_issues=int(resolved_count or 0),
        average_resolution_hours=float(average_seconds) / SECONDS_PER_HOUR
        if average_seconds
        else None,
        average_rating=float(average_rating) if average_rating else None,
    )


def _in_window(days: int) -> tuple:
    return (Issue.is_deleted.is_(False), Issue.created_at >= now_utc() - timedelta(days=days))


async def find_ward_stats(session: AsyncSession, ward_name: str, *, days: int) -> WardStats:
    """Counts and averages for issues reported in ``ward_name`` over the last ``days``."""
    row = (
        await session.execute(
            select(*_stats_columns()).where(Issue.ward == ward_name, *_in_window(days))
        )
    ).one()
    return _to_stats(*row)


async def list_ward_stats(
    session: AsyncSession, *, days: int, min_issues: int
) -> list[tuple[str, WardStats]]:
    """Every named ward with at least ``min_issues`` issues reported over the last ``days``."""
    rows = await session.execute(
        select(Issue.ward, *_stats_columns())
        .where(Issue.ward.is_not(None), Issue.ward != "", *_in_window(days))
        .group_by(Issue.ward)
        .having(func.count(Issue.id) >= min_issues)
    )
    return [(ward, _to_stats(*stats)) for ward, *stats in rows.all()]

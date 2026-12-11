"""Ward health: one 0-100 score for how well a ward's issues get handled.

The one formula. The citizen home banner (``/issues/ward-health``) and the
public leaderboard share it, so a ward shows the same score in the app and on
the leaderboard.

    score = 50% handling + 25% speed + 25% citizen rating

- handling: how much of the ward's open work is a problem, 0-100.
      weight of open work = 1.0 per open issue past its SLA or escalated
                          + 0.1 per open issue still inside its SLA
      handling = 100 x (1 - weight of open work / (total issues + 3))
  A resolved issue weighs nothing. An issue reported five minutes ago is work
  that is on time, not a failure, so it weighs a tenth of an overdue one. The
  3 in the denominator stands for three well-handled issues every ward starts
  with, so a ward with one or two reports cannot swing to red on its own.
- speed: average hours to resolve; 24 h or less scores 100, 168 h or more 0, linear between
- rating: average citizen rating, 1 star = 0, 5 stars = 100

A part with no data yet (nothing resolved, nothing rated) is left out and the
other parts' weights are scaled up to make 100; it is reported as 100, since
there is nothing to hold against the ward. A ward with no issues scores 100.

Worked examples: one report filed five minutes ago scores 97.5 (it was 30
under the old "resolved / total" formula); one overdue issue and nothing else
75; ten overdue issues and nothing else 23.

``resolution_rate`` (resolved / total) is still reported for display; it is no
longer a part of the score.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.issues import FINISHED_ISSUE_STATUSES, OPEN_ISSUE_STATUSES
from app.core.time import now_utc
from app.models.issue_model import Issue
from app.repositories.issue_repository import sla_deadline

HANDLING_WEIGHT = 0.50
SPEED_WEIGHT = 0.25
RATING_WEIGHT = 0.25
OVERDUE_ISSUE_WEIGHT = 1.0
ON_TRACK_ISSUE_WEIGHT = 0.1
WELL_HANDLED_ISSUES_EVERY_WARD_STARTS_WITH = 3
FAST_RESOLUTION_HOURS = 24
SLOW_RESOLUTION_HOURS = 168
LOWEST_RATING = 1
HIGHEST_RATING = 5
PERFECT_SCORE = 100.0
DEFAULT_WINDOW_DAYS = 30
SECONDS_PER_HOUR = 3600


@dataclass(frozen=True)
class WardStats:
    total_issues: int
    open_issues: int
    resolved_issues: int
    average_resolution_hours: Optional[float]
    average_rating: Optional[float]
    # Open issues past their SLA deadline or escalated. Defaults to 0 so stats cached
    # before this field existed still load.
    open_overdue_issues: int = 0


@dataclass(frozen=True)
class WardHealth:
    score: float
    handling_score: float
    resolution_rate: float
    speed_score: float
    rating_score: float


def calculate_ward_health(stats: WardStats) -> WardHealth:
    """The score and its parts, each 0-100 (the formula is in the module docstring)."""
    if stats.total_issues == 0:
        return WardHealth(
            score=PERFECT_SCORE,
            handling_score=PERFECT_SCORE,
            resolution_rate=PERFECT_SCORE,
            speed_score=PERFECT_SCORE,
            rating_score=PERFECT_SCORE,
        )
    open_overdue = min(stats.open_overdue_issues, stats.open_issues)
    open_on_track = stats.open_issues - open_overdue
    open_work = open_overdue * OVERDUE_ISSUE_WEIGHT + open_on_track * ON_TRACK_ISSUE_WEIGHT
    handling_score = max(
        0.0,
        PERFECT_SCORE
        * (1 - open_work / (stats.total_issues + WELL_HANDLED_ISSUES_EVERY_WARD_STARTS_WITH)),
    )
    weighted_parts = [(handling_score, HANDLING_WEIGHT)]

    speed_score = PERFECT_SCORE
    if stats.average_resolution_hours is not None:
        span_hours = SLOW_RESOLUTION_HOURS - FAST_RESOLUTION_HOURS
        hours_past_fast = stats.average_resolution_hours - FAST_RESOLUTION_HOURS
        speed_score = max(0.0, min(PERFECT_SCORE, 100 - hours_past_fast / span_hours * 100))
        weighted_parts.append((speed_score, SPEED_WEIGHT))

    rating_score = PERFECT_SCORE
    if stats.average_rating is not None:
        rating_score = (
            (stats.average_rating - LOWEST_RATING) / (HIGHEST_RATING - LOWEST_RATING) * 100
        )
        weighted_parts.append((rating_score, RATING_WEIGHT))

    score = sum(part * weight for part, weight in weighted_parts) / sum(
        weight for _, weight in weighted_parts
    )
    return WardHealth(
        score=round(score, 1),
        handling_score=round(handling_score, 1),
        resolution_rate=round(stats.resolved_issues / stats.total_issues * 100, 1),
        speed_score=round(speed_score, 1),
        rating_score=round(rating_score, 1),
    )


def _stats_columns(now: datetime) -> tuple:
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
        func.count(Issue.id).filter(
            Issue.status.in_(OPEN_ISSUE_STATUSES),
            or_(Issue.is_escalated.is_(True), sla_deadline() < now),
        ),
    )


def _to_stats(
    total, open_count, resolved_count, average_seconds, average_rating, overdue_count
) -> WardStats:
    return WardStats(
        total_issues=int(total or 0),
        open_issues=int(open_count or 0),
        resolved_issues=int(resolved_count or 0),
        average_resolution_hours=float(average_seconds) / SECONDS_PER_HOUR
        if average_seconds
        else None,
        average_rating=float(average_rating) if average_rating else None,
        open_overdue_issues=int(overdue_count or 0),
    )


def _in_window(now: datetime, days: int) -> tuple:
    return (Issue.is_deleted.is_(False), Issue.created_at >= now - timedelta(days=days))


async def find_ward_stats(session: AsyncSession, ward_name: str, *, days: int) -> WardStats:
    """Counts and averages for issues reported in ``ward_name`` over the last ``days``."""
    now = now_utc()
    row = (
        await session.execute(
            select(*_stats_columns(now)).where(Issue.ward == ward_name, *_in_window(now, days))
        )
    ).one()
    return _to_stats(*row)


async def list_ward_stats(
    session: AsyncSession, *, days: int, min_issues: int
) -> list[tuple[str, WardStats]]:
    """Every named ward with at least ``min_issues`` issues reported over the last ``days``."""
    now = now_utc()
    rows = await session.execute(
        select(Issue.ward, *_stats_columns(now))
        .where(Issue.ward.is_not(None), Issue.ward != "", *_in_window(now, days))
        .group_by(Issue.ward)
        .having(func.count(Issue.id) >= min_issues)
    )
    return [(ward, _to_stats(*stats)) for ward, *stats in rows.all()]

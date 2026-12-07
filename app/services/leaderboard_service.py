"""The one leaderboard, the reward summary and the badge gallery (B21).

There were three boards with three meanings of "points": the rewards board summed the
ledger, the worker app multiplied finished tasks by the average rating with its own level
tiers, and the admin console did the same under the name "score". "Completed" meant
resolved or closed on two of them and resolved only on the worker report, and none skipped
deleted issues. Every board now comes from ``RewardRepository.list_ranked``: ledger points
in an optional window, ranks counted from the page's offset, and levels from lifetime
points (the window used to set the level too). A user without a name is "Unknown"; the
worker boards showed the phone number instead.
"""

from datetime import timedelta
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import UserRole
from app.core.deps import user_scope_filter
from app.core.time import now_utc
from app.models.user_model import User
from app.repositories.reward_repository import RankedUser, RewardRepository
from app.schemas.reward_schemas import (
    AdminWorkerLeaderboardEntryResponse,
    BadgeDefinitionResponse,
    EarnedBadgeResponse,
    LeaderboardEntryResponse,
    RewardSummaryResponse,
    RewardTransactionResponse,
)
from app.services.rewards_service import (
    BADGE_DEFINITIONS,
    next_level_threshold,
    points_to_level,
)

UNNAMED_USER_LABEL = "Unknown"
RECENT_TRANSACTIONS_LISTED = 10
DEFAULT_BADGE_ICON = "badge"


def _window_start(days: Optional[int]):
    return now_utc() - timedelta(days=days) if days else None


def _to_entry(ranked: RankedUser, rank: int) -> LeaderboardEntryResponse:
    level, level_name = points_to_level(ranked.lifetime_points)
    return LeaderboardEntryResponse(
        rank=rank,
        user_id=ranked.user.id,
        name=ranked.user.name or UNNAMED_USER_LABEL,
        ward=ranked.ward_name,
        total_points=ranked.points,
        level=level,
        level_name=level_name,
        badge_count=ranked.badge_count,
        tasks_completed=ranked.tasks_completed,
        avg_rating=ranked.avg_rating,
    )


async def list_leaderboard(
    session: AsyncSession,
    role: UserRole,
    *,
    offset: int,
    limit: int,
    days: Optional[int] = None,
) -> tuple[list[LeaderboardEntryResponse], int]:
    """Active users of ``role`` by ledger points in the last ``days`` (all time when None)."""
    rows, total = await RewardRepository(session).list_ranked(
        role, since=_window_start(days), offset=offset, limit=limit
    )
    return [_to_entry(row, offset + position) for position, row in enumerate(rows, 1)], total


async def find_own_entry(
    session: AsyncSession, user: User, *, days: Optional[int] = None
) -> Optional[LeaderboardEntryResponse]:
    """The user's own row with their true rank; None without points in the window."""
    found = await RewardRepository(session).find_ranked(user, since=_window_start(days))
    if found is None:
        return None
    ranked, rank = found
    return _to_entry(ranked, rank)


async def list_admin_worker_leaderboard(
    session: AsyncSession,
    admin: User,
    *,
    offset: int,
    limit: int,
    days: Optional[int] = None,
) -> tuple[list[AdminWorkerLeaderboardEntryResponse], int]:
    """The same board for workers inside the admin's jurisdiction, with contact and workload.

    The phone is an admin field here and never stands in for a missing name.
    """
    repository = RewardRepository(session)
    rows, total = await repository.list_ranked(
        UserRole.WORKER,
        since=_window_start(days),
        offset=offset,
        limit=limit,
        user_filters=user_scope_filter(admin),
    )
    workloads = await repository.find_workloads([row.user.id for row in rows])
    entries = []
    for position, row in enumerate(rows, 1):
        workload = workloads.get(row.user.id)
        tasks_total = workload.tasks_total if workload else 0
        entries.append(
            AdminWorkerLeaderboardEntryResponse(
                **_to_entry(row, offset + position).model_dump(),
                phone=row.user.phone,
                department=row.user.department,
                is_online=row.user.is_online,
                is_available=row.user.is_available,
                tasks_total=tasks_total,
                tasks_in_progress=workload.tasks_in_progress if workload else 0,
                resolution_rate=(
                    round(row.tasks_completed / tasks_total * 100, 1) if tasks_total else 0.0
                ),
            )
        )
    return entries, total


async def get_reward_summary(session: AsyncSession, user: User) -> RewardSummaryResponse:
    repository = RewardRepository(session)
    total_points = await repository.total_points(user.id)
    level, level_name = points_to_level(total_points)
    recent = await repository.list_recent(user.id, limit=RECENT_TRANSACTIONS_LISTED)
    badges = await repository.list_badges(user.id)
    return RewardSummaryResponse(
        total_points=total_points,
        rank=await repository.count_ahead_of(user, total_points, since=None),
        level=level,
        level_name=level_name,
        next_level_points=next_level_threshold(level),
        recent_transactions=[
            RewardTransactionResponse(
                id=transaction.id,
                points=transaction.points,
                event_type=transaction.event_type,
                note=transaction.note,
                earned_at=transaction.created_at,
            )
            for transaction in recent
        ],
        badges=[
            EarnedBadgeResponse(
                key=badge.badge_key,
                name=BADGE_DEFINITIONS.get(badge.badge_key, {}).get("name", badge.badge_key),
                description=BADGE_DEFINITIONS.get(badge.badge_key, {}).get("description", ""),
                icon=BADGE_DEFINITIONS.get(badge.badge_key, {}).get("icon", DEFAULT_BADGE_ICON),
                earned_at=badge.earned_at,
            )
            for badge in badges
        ],
    )


def list_badge_definitions(role: Optional[UserRole] = None) -> list[BadgeDefinitionResponse]:
    return [
        BadgeDefinitionResponse(
            key=key,
            name=definition["name"],
            description=definition["description"],
            icon=definition["icon"],
            role=definition["role"],
        )
        for key, definition in BADGE_DEFINITIONS.items()
        if role is None or definition["role"] == role
    ]

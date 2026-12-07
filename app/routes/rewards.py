"""
Rewards Routes (legacy paths)
=============================
Adapters over ``app/services/leaderboard_service.py``, which ``/api/v1/rewards`` also
serves. They keep the old shapes: bare lists, ``limit``/``offset`` paging. The mobile app
sends ``page``/``size``, which these paths ignored, so it always got ten rows; both work now.
"""

from typing import List, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import UserRole
from app.core.database import get_async_session
from app.core.deps import get_current_user_async
from app.models.user_model import User
from app.schemas.reward_schemas import (
    BadgeDefinitionResponse,
    LeaderboardEntryResponse,
    RewardSummaryResponse,
)
from app.services import leaderboard_service

router = APIRouter(tags=["Rewards"])

MAX_LEADERBOARD_ROWS = 50

_PERIOD_DAYS = Query(
    None,
    ge=1,
    le=365,
    description="Rank on points earned in the last N days. Omit for all-time.",
)


@router.get(
    "/me/rewards",
    response_model=RewardSummaryResponse,
    summary="Legacy: use GET /api/v1/rewards/me",
)
async def my_rewards(
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> RewardSummaryResponse:
    return await leaderboard_service.get_reward_summary(session, current_user)


async def _legacy_board(
    session: AsyncSession,
    role: UserRole,
    limit: int,
    offset: int,
    page: Optional[int],
    size: Optional[int],
    days: Optional[int],
) -> List[LeaderboardEntryResponse]:
    if page is not None or size is not None:
        limit = size or limit
        offset = ((page or 1) - 1) * limit
    entries, _ = await leaderboard_service.list_leaderboard(
        session, role, offset=offset, limit=limit, days=days
    )
    return entries


@router.get(
    "/leaderboard/citizens",
    response_model=List[LeaderboardEntryResponse],
    summary="Legacy: use GET /api/v1/rewards/leaderboard?role=citizen",
)
async def citizen_leaderboard(
    limit: int = Query(10, ge=1, le=MAX_LEADERBOARD_ROWS),
    offset: int = Query(0, ge=0),
    page: Optional[int] = Query(None, ge=1),
    size: Optional[int] = Query(None, ge=1, le=MAX_LEADERBOARD_ROWS),
    days: Optional[int] = _PERIOD_DAYS,
    _current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> List[LeaderboardEntryResponse]:
    return await _legacy_board(session, UserRole.CITIZEN, limit, offset, page, size, days)


@router.get(
    "/leaderboard/workers",
    response_model=List[LeaderboardEntryResponse],
    summary="Legacy: use GET /api/v1/rewards/leaderboard?role=worker",
)
async def worker_leaderboard_rewards(
    limit: int = Query(10, ge=1, le=MAX_LEADERBOARD_ROWS),
    offset: int = Query(0, ge=0),
    page: Optional[int] = Query(None, ge=1),
    size: Optional[int] = Query(None, ge=1, le=MAX_LEADERBOARD_ROWS),
    days: Optional[int] = _PERIOD_DAYS,
    _current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> List[LeaderboardEntryResponse]:
    return await _legacy_board(session, UserRole.WORKER, limit, offset, page, size, days)


@router.get(
    "/badges",
    response_model=List[BadgeDefinitionResponse],
    summary="Legacy: use GET /api/v1/rewards/badges",
)
async def list_all_badges(
    role: Optional[str] = Query(None, description="Filter by role: citizen | worker"),
    _current_user: User = Depends(get_current_user_async),
) -> List[BadgeDefinitionResponse]:
    if role not in (UserRole.CITIZEN, UserRole.WORKER):
        return leaderboard_service.list_badge_definitions(None) if role is None else []
    return leaderboard_service.list_badge_definitions(UserRole(role))

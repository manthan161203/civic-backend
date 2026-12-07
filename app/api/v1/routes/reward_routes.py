"""``/api/v1/rewards``: the caller's points and badges, the leaderboard and the badge gallery."""

from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import UserRole
from app.core.database import get_async_session
from app.core.deps import get_current_user_async
from app.core.pagination import PageParams, build_page, get_page_params
from app.models.user_model import User
from app.schemas.api_response_schemas import ApiResponse, PageResponse
from app.schemas.reward_schemas import (
    BadgeDefinitionResponse,
    LeaderboardEntryResponse,
    RewardSummaryResponse,
)
from app.services import leaderboard_service

router = APIRouter(prefix="/rewards", tags=["Rewards"])

SIGNED_IN: dict[int | str, dict[str, Any]] = {401: {"description": "Not signed in"}}
RankedRole = Literal[UserRole.CITIZEN, UserRole.WORKER]
WINDOW_DAYS = Query(
    None, ge=1, le=365, description="Rank on points earned in the last N days; omit for all time"
)


@router.get(
    "/me",
    response_model=ApiResponse[RewardSummaryResponse],
    summary="Your points, level, rank among your role, recent ledger entries and badges",
    responses=SIGNED_IN,
)
async def get_my_rewards(
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[RewardSummaryResponse]:
    return ApiResponse(data=await leaderboard_service.get_reward_summary(session, current_user))


@router.get(
    "/leaderboard",
    response_model=ApiResponse[PageResponse[LeaderboardEntryResponse]],
    summary="Citizens or workers ranked by ledger points, optionally in a window",
    responses={**SIGNED_IN, 422: {"description": "Unknown role, or days outside 1-365"}},
)
async def list_leaderboard(
    role: RankedRole = Query(...),
    days: Optional[int] = WINDOW_DAYS,
    page: PageParams = Depends(get_page_params),
    _current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[PageResponse[LeaderboardEntryResponse]]:
    entries, total = await leaderboard_service.list_leaderboard(
        session, UserRole(role), offset=page.offset, limit=page.size, days=days
    )
    return ApiResponse(data=build_page(entries, total, page))


@router.get(
    "/badges",
    response_model=ApiResponse[list[BadgeDefinitionResponse]],
    summary="Every badge, earned or not, for the gallery",
    responses=SIGNED_IN,
)
async def list_badges(
    role: Optional[RankedRole] = Query(None),
    _current_user: User = Depends(get_current_user_async),
) -> ApiResponse[list[BadgeDefinitionResponse]]:
    return ApiResponse(
        data=leaderboard_service.list_badge_definitions(UserRole(role) if role else None)
    )

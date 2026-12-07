"""``/api/v1/public``: the ward leaderboard and the issue map, without signing in."""

from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import IssueStatus
from app.core.database import get_async_session
from app.schemas.api_response_schemas import ApiResponse
from app.schemas.public_schemas import PublicIssueMarker, WardLeaderboardEntry
from app.services import public_service

router = APIRouter(prefix="/public", tags=["Public"])


@router.get(
    "/leaderboard",
    response_model=ApiResponse[list[WardLeaderboardEntry]],
    summary="Wards with at least 3 recent issues, ranked by ward health score",
)
async def get_leaderboard(
    limit: int = Query(25, ge=1, le=100, description="Wards to return"),
    days: int = Query(30, ge=1, le=365, description="Score window in days"),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[list[WardLeaderboardEntry]]:
    entries = await public_service.get_leaderboard(session, limit=limit, days=days)
    return ApiResponse(data=entries)


@router.get(
    "/issues/map",
    response_model=ApiResponse[list[PublicIssueMarker]],
    summary="Issues that are not closed, newest first, without reporters",
    responses={
        400: {"description": "lat without lng, or lng without lat"},
        422: {"description": "An unknown status, or a radius outside 0-50 km"},
    },
)
async def list_map_markers(
    lat: Optional[float] = Query(None, ge=-90, le=90, description="Centre latitude"),
    lng: Optional[float] = Query(None, ge=-180, le=180, description="Centre longitude"),
    radius_km: float = Query(5.0, gt=0, le=50.0, description="Radius around the centre"),
    issue_type: Optional[str] = Query(None, max_length=100),
    status_filter: Optional[IssueStatus] = Query(None, alias="status"),
    limit: int = Query(200, ge=1, le=500),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[list[PublicIssueMarker]]:
    markers = await public_service.list_map_markers(
        session,
        lat=lat,
        lng=lng,
        radius_km=radius_km,
        issue_type=issue_type,
        status=status_filter,
        limit=limit,
    )
    return ApiResponse(data=markers)

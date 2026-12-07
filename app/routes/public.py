"""Legacy public paths: adapters over ``public_service`` (use ``/api/v1/public``)."""

from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import IssueStatus
from app.core.database import get_async_session
from app.schemas.public_schemas import PublicIssueMarker, WardLeaderboardEntry
from app.services import public_service

router = APIRouter(prefix="/public", tags=["Public"])


@router.get(
    "/leaderboard",
    response_model=list[WardLeaderboardEntry],
    summary="Legacy: use GET /api/v1/public/leaderboard",
)
async def ward_health_leaderboard(
    limit: int = Query(25, ge=1, le=100, description="Number of wards to return"),
    days: int = Query(30, ge=1, le=365, description="Score window in days"),
    session: AsyncSession = Depends(get_async_session),
) -> list[WardLeaderboardEntry]:
    return await public_service.get_leaderboard(session, limit=limit, days=days)


@router.get(
    "/issues/map",
    response_model=list[PublicIssueMarker],
    summary="Legacy: use GET /api/v1/public/issues/map",
)
async def public_issue_map(
    lat: Optional[float] = Query(None, ge=-90, le=90),
    lng: Optional[float] = Query(None, ge=-180, le=180),
    radius_km: float = Query(5.0, gt=0, le=50.0),
    issue_type: Optional[str] = Query(None, max_length=100),
    status_filter: Optional[IssueStatus] = Query(None, alias="status"),
    limit: int = Query(200, ge=1, le=500),
    session: AsyncSession = Depends(get_async_session),
) -> list[PublicIssueMarker]:
    return await public_service.list_map_markers(
        session,
        lat=lat,
        lng=lng,
        radius_km=radius_km,
        issue_type=issue_type,
        status=status_filter,
        limit=limit,
    )

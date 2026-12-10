"""``/api/v1/public``: the ward leaderboard, the issue map and the website's contact form,
without signing in."""

from typing import Optional

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.contact import CONTACT_RATE_LIMIT
from app.constants.enums import IssueStatus
from app.core.database import get_async_session
from app.core.rate_limit import limiter
from app.schemas.api_response_schemas import ApiResponse
from app.schemas.contact_schemas import ContactMessageRequest
from app.schemas.public_schemas import PublicIssueMarker, WardLeaderboardEntry
from app.services import contact_service, public_service

router = APIRouter(prefix="/public", tags=["Public"])

CONTACT_SENT_MESSAGE = "Thank you. Your message has reached our team, and we will reply by email."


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


@router.post(
    "/contact",
    response_model=ApiResponse[None],
    summary="Send a message from the website's contact form to the support team",
    responses={
        422: {"description": "A missing or invalid name, email, phone or message"},
        429: {"description": "More than 5 messages an hour from one address"},
        503: {"description": "The email could not be sent"},
    },
)
@limiter.limit(CONTACT_RATE_LIMIT)
async def send_contact_message(request: Request, body: ContactMessageRequest) -> ApiResponse[None]:
    await contact_service.send_contact_message(body)
    return ApiResponse(message=CONTACT_SENT_MESSAGE)

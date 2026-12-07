"""``/api/v1/admin/heatmap`` and ``/api/v1/admin/sos``: the admin map and the SOS banner."""

from datetime import date
from typing import Any, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import ADMIN_ROLES
from app.core.database import get_async_session
from app.core.deps import require_role_async
from app.models.user_model import User
from app.schemas.admin_map_schemas import HeatmapResponse, SosIssueResponse, TimeMachineResponse
from app.schemas.api_response_schemas import ApiResponse
from app.services import admin_map_service

router = APIRouter(prefix="/admin", tags=["Admin: map"])

require_admin = require_role_async(*ADMIN_ROLES)

ADMIN_ONLY: dict[int | str, dict[str, Any]] = {
    401: {"description": "Not signed in"},
    403: {"description": "Not an admin"},
}


@router.get(
    "/heatmap",
    response_model=ApiResponse[HeatmapResponse],
    summary="Unfinished issues in your area as weighted map points (at most 5,000)",
    responses=ADMIN_ONLY,
)
async def get_heatmap(
    issue_type: Optional[str] = Query(None, max_length=100),
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[HeatmapResponse]:
    return ApiResponse(data=await admin_map_service.get_heatmap(session, admin, issue_type))


@router.get(
    "/heatmap/time-machine",
    response_model=ApiResponse[TimeMachineResponse],
    summary="The issues open at the end of each day in a range of up to 90 days",
    responses={
        **ADMIN_ONLY,
        400: {"description": "The range is over 90 days or ends before it starts"},
        422: {"description": "A malformed date, or an interval outside 1-365 days"},
    },
)
async def get_time_machine(
    start_date: date = Query(..., description="YYYY-MM-DD"),
    end_date: date = Query(..., description="YYYY-MM-DD"),
    interval_days: int = Query(1, ge=1, le=365, description="Days between snapshots"),
    issue_type: Optional[str] = Query(None, max_length=100),
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[TimeMachineResponse]:
    snapshots = await admin_map_service.get_time_machine(
        session,
        admin,
        start_date=start_date,
        end_date=end_date,
        interval_days=interval_days,
        issue_type=issue_type,
    )
    return ApiResponse(data=snapshots)


@router.get(
    "/sos",
    response_model=ApiResponse[list[SosIssueResponse]],
    summary="Unfinished SOS issues in your area, newest first",
    responses=ADMIN_ONLY,
)
async def list_active_sos(
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[list[SosIssueResponse]]:
    return ApiResponse(data=await admin_map_service.list_active_sos(session, admin))

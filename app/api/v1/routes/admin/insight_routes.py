"""``/api/v1/admin``: the dashboard, charts, insights, ward digest and SLA risks of the admin's area."""

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import ADMIN_ROLES
from app.core.database import get_async_session
from app.core.deps import require_role_async
from app.models.user_model import User
from app.schemas.admin_insight_schemas import (
    AdminAnalyticsResponse,
    AdminDashboardResponse,
    AdminInsightsResponse,
    SlaRiskResponse,
    WardDigestResponse,
)
from app.schemas.api_response_schemas import ApiResponse
from app.services import admin_insight_service

router = APIRouter(prefix="/admin", tags=["Admin: dashboard and insights"])

require_admin = require_role_async(*ADMIN_ROLES)

ADMIN_ONLY: dict[int | str, dict[str, Any]] = {
    401: {"description": "Not signed in"},
    403: {"description": "Not an admin"},
}
PERIOD_DAYS = Query(30, ge=7, le=90, description="Length of the period, in days")


@router.get(
    "/dashboard",
    response_model=ApiResponse[AdminDashboardResponse],
    summary="Open, in progress, finished today and online workers in your area",
    responses=ADMIN_ONLY,
)
async def get_dashboard(
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[AdminDashboardResponse]:
    return ApiResponse(data=await admin_insight_service.get_dashboard(session, admin))


@router.get(
    "/analytics",
    response_model=ApiResponse[AdminAnalyticsResponse],
    summary="Issues reported in the period by local day, type, status, priority and ward",
    responses={**ADMIN_ONLY, 422: {"description": "days outside 7-90"}},
)
async def get_analytics(
    days: int = PERIOD_DAYS,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[AdminAnalyticsResponse]:
    return ApiResponse(data=await admin_insight_service.get_analytics(session, admin, days))


@router.get(
    "/insights",
    response_model=ApiResponse[AdminInsightsResponse],
    summary="AI quality, category and ward movement and throughput, with a written summary",
    responses={**ADMIN_ONLY, 422: {"description": "days outside 7-90"}},
)
async def get_insights(
    days: int = PERIOD_DAYS,
    narrative: bool = Query(True, description="Add a written summary if AI is available"),
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[AdminInsightsResponse]:
    insights = await admin_insight_service.get_insights(
        session, admin, days, with_narrative=narrative
    )
    return ApiResponse(data=insights)


@router.get(
    "/insights/ward-digest",
    response_model=ApiResponse[WardDigestResponse],
    summary="One ward's last week against the week before, written up (AI_WARD_DIGEST_ENABLED)",
    responses={**ADMIN_ONLY, 404: {"description": "No such ward in your area"}},
)
async def get_ward_digest(
    ward_id: uuid.UUID = Query(...),
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[WardDigestResponse]:
    return ApiResponse(data=await admin_insight_service.get_ward_digest(session, admin, ward_id))


@router.get(
    "/insights/sla-risks",
    response_model=ApiResponse[SlaRiskResponse],
    summary="Open issues closest to their SLA deadline and why (AI_SLA_RISK_ENABLED)",
    responses=ADMIN_ONLY,
)
async def get_sla_risks(
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[SlaRiskResponse]:
    return ApiResponse(data=await admin_insight_service.get_sla_risks(session, admin))

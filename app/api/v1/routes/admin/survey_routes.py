"""``/api/v1/admin/surveys``: satisfaction totals and answers inside the admin's jurisdiction."""

from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import ADMIN_ROLES
from app.core.database import get_async_session
from app.core.deps import require_role_async
from app.core.pagination import PageParams, get_page_params
from app.models.user_model import User
from app.schemas.api_response_schemas import ApiResponse, PageResponse
from app.schemas.survey_schemas import SurveyResponse, SurveyStatsResponse
from app.services import survey_service

router = APIRouter(prefix="/admin/surveys", tags=["Admin: surveys"])

ADMIN_ONLY: dict[int | str, dict[str, Any]] = {
    401: {"description": "Not signed in"},
    403: {"description": "Not an admin"},
}
DEFAULT_PERIOD_DAYS = 30
MAX_PERIOD_DAYS = 365


@router.get(
    "/stats",
    response_model=ApiResponse[SurveyStatsResponse],
    summary="Survey totals over the last `days` days",
    responses=ADMIN_ONLY,
)
async def get_survey_stats(
    days: int = Query(DEFAULT_PERIOD_DAYS, ge=1, le=MAX_PERIOD_DAYS),
    admin: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[SurveyStatsResponse]:
    return ApiResponse(data=await survey_service.calculate_stats(session, admin, days))


@router.get(
    "",
    response_model=ApiResponse[PageResponse[SurveyResponse]],
    summary="Survey answers from the last `days` days, newest first, without who wrote them",
    responses=ADMIN_ONLY,
)
async def list_surveys(
    days: int = Query(DEFAULT_PERIOD_DAYS, ge=1, le=MAX_PERIOD_DAYS),
    page: PageParams = Depends(get_page_params),
    admin: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[PageResponse[SurveyResponse]]:
    return ApiResponse(data=await survey_service.list_in_scope(session, admin, days, page))

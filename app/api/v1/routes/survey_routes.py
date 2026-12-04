"""``/api/v1/issues/{issue_id}/survey`` and ``/api/v1/me/surveys``: the reporter's verdict."""

import uuid
from typing import Any

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_async_session
from app.core.deps import get_current_user_async
from app.core.pagination import PageParams, get_page_params
from app.models.user_model import User
from app.schemas.api_response_schemas import ApiResponse, PageResponse
from app.schemas.survey_schemas import SurveyCreateRequest, SurveyResponse
from app.services import survey_service

router = APIRouter(tags=["Surveys"])

SIGNED_IN: dict[int | str, dict[str, Any]] = {401: {"description": "Not signed in"}}


@router.post(
    "/issues/{issue_id}/survey",
    response_model=ApiResponse[SurveyResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Answer the satisfaction survey for a resolved issue you reported",
    responses={
        **SIGNED_IN,
        400: {"description": "The issue is not resolved yet"},
        403: {"description": "Not the issue's reporter"},
        404: {"description": "The issue does not exist"},
        409: {"description": "A survey was already submitted"},
    },
)
async def submit_survey(
    issue_id: uuid.UUID,
    body: SurveyCreateRequest,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[SurveyResponse]:
    survey = await survey_service.submit_survey(session, issue_id, current_user, body)
    return ApiResponse(data=survey, message="Thanks, your feedback helps.")


@router.get(
    "/issues/{issue_id}/survey",
    response_model=ApiResponse[SurveyResponse],
    summary="The issue's survey: its reporter, its worker, or an admin in scope",
    responses={**SIGNED_IN, 404: {"description": "No survey the caller may read"}},
)
async def get_survey(
    issue_id: uuid.UUID,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[SurveyResponse]:
    return ApiResponse(data=await survey_service.get_survey(session, issue_id, current_user))


@router.get(
    "/me/surveys",
    response_model=ApiResponse[PageResponse[SurveyResponse]],
    summary="The surveys the caller answered, newest first",
    responses=SIGNED_IN,
)
async def list_my_surveys(
    page: PageParams = Depends(get_page_params),
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[PageResponse[SurveyResponse]]:
    return ApiResponse(data=await survey_service.list_mine(session, current_user, page))

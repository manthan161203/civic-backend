"""``/api/v1/custom-issue-types``: the approved extra types citizens can pick."""

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_async_session
from app.core.deps import get_current_user_async
from app.models.user_model import User
from app.schemas.api_response_schemas import ApiResponse
from app.schemas.custom_issue_type_schemas import CustomIssueTypeResponse
from app.services import custom_issue_type_service

router = APIRouter(prefix="/custom-issue-types", tags=["Issue types"])


@router.get(
    "",
    response_model=ApiResponse[list[CustomIssueTypeResponse]],
    summary="Approved custom issue types, most used first",
    responses={401: {"description": "Not signed in"}},
)
async def list_approved_custom_types(
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[list[CustomIssueTypeResponse]]:
    return ApiResponse(data=await custom_issue_type_service.list_types(session, is_approved=True))

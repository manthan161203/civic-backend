"""``/api/v1/admin/custom-issue-types``: the labels citizens typed, and approving them."""

import uuid
from typing import Any, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import ADMIN_ROLES
from app.core.database import get_async_session
from app.core.deps import require_role_async
from app.models.user_model import User
from app.schemas.api_response_schemas import ApiResponse
from app.schemas.custom_issue_type_schemas import CustomIssueTypeResponse
from app.services import custom_issue_type_service

router = APIRouter(prefix="/admin/custom-issue-types", tags=["Admin: issue types"])

ADMIN_ONLY: dict[int | str, dict[str, Any]] = {
    401: {"description": "Not signed in"},
    403: {"description": "Not an admin"},
}


@router.get(
    "",
    response_model=ApiResponse[list[CustomIssueTypeResponse]],
    summary="Custom issue types, most used first; filter by approval",
    responses=ADMIN_ONLY,
)
async def list_custom_types(
    is_approved: Optional[bool] = Query(None),
    admin: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[list[CustomIssueTypeResponse]]:
    return ApiResponse(
        data=await custom_issue_type_service.list_types(session, is_approved=is_approved)
    )


@router.post(
    "/{type_id}/approve",
    response_model=ApiResponse[CustomIssueTypeResponse],
    summary="Approve a custom issue type for every citizen (state admin only)",
    responses={
        **ADMIN_ONLY,
        403: {"description": "Not the state admin"},
        404: {"description": "No such custom issue type"},
    },
)
async def approve_custom_type(
    type_id: uuid.UUID,
    admin: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[CustomIssueTypeResponse]:
    return ApiResponse(data=await custom_issue_type_service.approve_type(session, type_id, admin))

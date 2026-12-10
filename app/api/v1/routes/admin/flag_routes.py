"""``/api/v1/admin/flags``: reports citizens made about issues and comments in the admin's area."""

import uuid
from typing import Any, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import ADMIN_ROLES, FlagStatus
from app.core.database import get_async_session
from app.core.deps import require_role_async
from app.core.pagination import PageParams, get_page_params
from app.models.user_model import User
from app.schemas.admin_flag_schemas import AdminFlagResponse, FlagReviewRequest
from app.schemas.api_response_schemas import ApiResponse, PageResponse
from app.services import admin_flag_service

router = APIRouter(prefix="/admin/flags", tags=["Admin: moderation"])

require_admin = require_role_async(*ADMIN_ROLES)

ADMIN_ONLY: dict[int | str, dict[str, Any]] = {
    401: {"description": "Not signed in"},
    403: {"description": "Not an admin"},
}


@router.get(
    "",
    response_model=ApiResponse[PageResponse[AdminFlagResponse]],
    summary="Flags on live issues in your area, newest first",
    responses={**ADMIN_ONLY, 422: {"description": "An unknown status"}},
)
async def list_flags(
    status_filter: Optional[FlagStatus] = Query(None, alias="status"),
    page: PageParams = Depends(get_page_params),
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[PageResponse[AdminFlagResponse]]:
    flags = await admin_flag_service.list_flags(session, admin, status_filter, page)
    return ApiResponse(data=flags)


@router.patch(
    "/{flag_id}",
    response_model=ApiResponse[AdminFlagResponse],
    summary="Mark a flag in your area reviewed or dismissed",
    responses={
        **ADMIN_ONLY,
        404: {"description": "No such flag in your area"},
        409: {"description": "Someone else is changing this flag right now"},
    },
)
async def review_flag(
    flag_id: uuid.UUID,
    body: FlagReviewRequest,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[AdminFlagResponse]:
    flag = await admin_flag_service.review_flag(session, admin, flag_id, body.status)
    return ApiResponse(data=flag)

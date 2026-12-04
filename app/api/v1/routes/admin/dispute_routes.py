"""``/api/v1/admin/disputes``: disputes on issues inside the admin's jurisdiction."""

import uuid
from typing import Any, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import ADMIN_ROLES, DisputeStatus
from app.core.database import get_async_session
from app.core.deps import require_role_async
from app.core.pagination import PageParams, get_page_params
from app.models.user_model import User
from app.schemas.api_response_schemas import ApiResponse, PageResponse
from app.schemas.dispute_schemas import DisputeResponse, DisputeReviewRequest
from app.services import dispute_service

router = APIRouter(prefix="/admin/disputes", tags=["Admin: disputes"])

ADMIN_ONLY: dict[int | str, dict[str, Any]] = {
    401: {"description": "Not signed in"},
    403: {"description": "Not an admin"},
}


@router.get(
    "",
    response_model=ApiResponse[PageResponse[DisputeResponse]],
    summary="Disputes inside the admin's jurisdiction, newest first",
    responses=ADMIN_ONLY,
)
async def list_disputes(
    status: Optional[DisputeStatus] = Query(None),
    page: PageParams = Depends(get_page_params),
    admin: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[PageResponse[DisputeResponse]]:
    return ApiResponse(
        data=await dispute_service.list_in_scope(session, admin, page, status=status)
    )


@router.patch(
    "/{dispute_id}",
    response_model=ApiResponse[DisputeResponse],
    summary="Start reviewing a dispute, or accept or reject it",
    responses={
        **ADMIN_ONLY,
        404: {"description": "No such dispute inside the admin's jurisdiction"},
        409: {"description": "The dispute is already decided, or the issue is being changed"},
    },
)
async def review_dispute(
    dispute_id: uuid.UUID,
    body: DisputeReviewRequest,
    admin: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[DisputeResponse]:
    return ApiResponse(data=await dispute_service.review_dispute(session, dispute_id, admin, body))

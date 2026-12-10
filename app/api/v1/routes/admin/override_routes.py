"""``/api/v1/admin/overrides``: grants that let a sub-admin act outside their area (super admin)."""

import uuid
from typing import Any, Optional

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import UserRole
from app.core.database import get_async_session
from app.core.deps import require_role_async
from app.core.pagination import PageParams, get_page_params
from app.models.user_model import User
from app.schemas.admin_override_schemas import (
    OverrideGrantRequest,
    OverrideLogEntryResponse,
    OverrideResponse,
)
from app.schemas.api_response_schemas import ApiResponse, PageResponse
from app.services import admin_override_service

router = APIRouter(prefix="/admin/overrides", tags=["Admin: overrides"])

require_super_admin = require_role_async(UserRole.ADMIN)

SUPER_ONLY: dict[int | str, dict[str, Any]] = {
    401: {"description": "Not signed in"},
    403: {"description": "Not the super admin"},
}


@router.get(
    "",
    response_model=ApiResponse[PageResponse[OverrideResponse]],
    summary="Live grants (not revoked, not expired), newest first",
    responses=SUPER_ONLY,
)
async def list_overrides(
    admin_id: Optional[uuid.UUID] = Query(None, description="Only this admin's grants"),
    page: PageParams = Depends(get_page_params),
    _admin: User = Depends(require_super_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[PageResponse[OverrideResponse]]:
    overrides = await admin_override_service.list_live_overrides(session, page, admin_id=admin_id)
    return ApiResponse(data=overrides)


@router.post(
    "",
    response_model=ApiResponse[OverrideResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Let a sub-admin act in another ward, taluka or district, for a time or until revoked",
    responses={
        **SUPER_ONLY,
        404: {"description": "No such active sub-admin, or no such place at that level"},
        422: {
            "description": "Unknown level, a reason too short, or a duration outside 1 min-30 days"
        },
    },
)
async def grant_override(
    body: OverrideGrantRequest,
    admin: User = Depends(require_super_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[OverrideResponse]:
    return ApiResponse(data=await admin_override_service.grant_override(session, admin, body))


@router.post(
    "/{override_id}/revoke",
    response_model=ApiResponse[OverrideResponse],
    summary="End a grant now",
    responses={
        **SUPER_ONLY,
        404: {"description": "No such grant"},
        409: {"description": "Already revoked"},
    },
)
async def revoke_override(
    override_id: uuid.UUID,
    admin: User = Depends(require_super_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[OverrideResponse]:
    return ApiResponse(
        data=await admin_override_service.revoke_override(session, admin, override_id)
    )


@router.get(
    "/audit-log",
    response_model=ApiResponse[PageResponse[OverrideLogEntryResponse]],
    summary="Every grant and revocation, newest first",
    responses=SUPER_ONLY,
)
async def list_audit_log(
    admin_id: Optional[uuid.UUID] = Query(None),
    page: PageParams = Depends(get_page_params),
    _admin: User = Depends(require_super_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[PageResponse[OverrideLogEntryResponse]]:
    return ApiResponse(
        data=await admin_override_service.list_audit_log(session, page, admin_id=admin_id)
    )

"""``/api/v1/admin/citizens``: the citizens in the admin's area."""

import uuid
from typing import Any, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import ADMIN_ROLES
from app.core.database import get_async_session
from app.core.deps import require_role_async
from app.core.pagination import PageParams, get_page_params
from app.models.user_model import User
from app.schemas.admin_citizen_schemas import (
    AccountActiveResponse,
    CitizenProfileResponse,
    CitizenSummaryResponse,
)
from app.schemas.api_response_schemas import ApiResponse, PageResponse
from app.services import admin_citizen_service

router = APIRouter(prefix="/admin/citizens", tags=["Admin: citizens"])

require_admin = require_role_async(*ADMIN_ROLES)

ADMIN_ONLY: dict[int | str, dict[str, Any]] = {
    401: {"description": "Not signed in"},
    403: {"description": "Not an admin"},
}
ONE_CITIZEN: dict[int | str, dict[str, Any]] = {
    **ADMIN_ONLY,
    404: {"description": "No such citizen in your area"},
}


@router.get(
    "",
    response_model=ApiResponse[PageResponse[CitizenSummaryResponse]],
    summary="Citizens in your area, newest first, with their reported-issue counts",
    responses=ADMIN_ONLY,
)
async def list_citizens(
    ward: Optional[str] = Query(None),
    search: Optional[str] = Query(None, max_length=100, description="Name, phone or email"),
    page: PageParams = Depends(get_page_params),
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[PageResponse[CitizenSummaryResponse]]:
    citizens = await admin_citizen_service.list_citizens(
        session, admin, page, ward=ward, search=search
    )
    return ApiResponse(data=citizens)


@router.get(
    "/{citizen_id}",
    response_model=ApiResponse[CitizenProfileResponse],
    summary="A citizen's profile and issue counts",
    responses=ONE_CITIZEN,
)
async def get_citizen(
    citizen_id: uuid.UUID,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[CitizenProfileResponse]:
    return ApiResponse(data=await admin_citizen_service.get_citizen(session, admin, citizen_id))


@router.post(
    "/{citizen_id}/deactivate",
    response_model=ApiResponse[AccountActiveResponse],
    summary="Deactivate a citizen; every session ends and pushes stop",
    responses=ONE_CITIZEN,
)
async def deactivate_citizen(
    citizen_id: uuid.UUID,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[AccountActiveResponse]:
    return ApiResponse(
        data=await admin_citizen_service.deactivate_citizen(session, admin, citizen_id)
    )


@router.post(
    "/{citizen_id}/reactivate",
    response_model=ApiResponse[AccountActiveResponse],
    summary="Reactivate a citizen",
    responses=ONE_CITIZEN,
)
async def reactivate_citizen(
    citizen_id: uuid.UUID,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[AccountActiveResponse]:
    return ApiResponse(
        data=await admin_citizen_service.reactivate_citizen(session, admin, citizen_id)
    )

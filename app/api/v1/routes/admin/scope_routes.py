"""``/api/v1/admin/me/scope``: the signed-in admin's place in the hierarchy."""

from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import ADMIN_ROLES
from app.core.database import get_async_session
from app.core.deps import require_role_async
from app.models.user_model import User
from app.schemas.admin_issue_schemas import AdminScopeResponse
from app.schemas.api_response_schemas import ApiResponse
from app.services import admin_issue_service

router = APIRouter(prefix="/admin/me", tags=["Admin: scope"])

ADMIN_ONLY: dict[int | str, dict[str, Any]] = {
    401: {"description": "Not signed in"},
    403: {"description": "Not an admin"},
}


@router.get(
    "/scope",
    response_model=ApiResponse[AdminScopeResponse],
    summary="Your district, taluka and ward, by id and name",
    responses=ADMIN_ONLY,
)
async def get_my_scope(
    admin: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[AdminScopeResponse]:
    return ApiResponse(data=await admin_issue_service.get_scope(session, admin))

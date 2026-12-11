"""``/api/v1/admin``: admin accounts below the caller, role changes, and deleting a user."""

import uuid
from typing import Any, Optional

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import ADMIN_ROLES, UserRole
from app.core.database import get_async_session
from app.core.deps import require_role_async
from app.core.pagination import PageParams, get_page_params
from app.models.user_model import User
from app.schemas.admin_account_schemas import (
    SubAdminCreateRequest,
    SubAdminRole,
    SubAdminUpdateRequest,
    UserRoleChangeRequest,
)
from app.schemas.api_response_schemas import ApiResponse, PageResponse
from app.schemas.auth_schemas import UserResponse
from app.services import admin_account_service

router = APIRouter(prefix="/admin", tags=["Admin: accounts"])

require_manager = require_role_async(UserRole.ADMIN, UserRole.DISTRICT_ADMIN, UserRole.TALUKA_ADMIN)

SIGNED_IN: dict[int | str, dict[str, Any]] = {401: {"description": "Not signed in"}}
PLACE_ERRORS: dict[int | str, dict[str, Any]] = {
    403: {"description": "The role or the place is outside what you may manage"},
    404: {"description": "No such ward, taluka or district"},
    409: {"description": "The phone or the email is already in use"},
    422: {
        "description": (
            "The place that matches the role is missing, or the email while sign-in codes "
            "go by email"
        )
    },
}


@router.get(
    "/admins",
    response_model=ApiResponse[PageResponse[UserResponse]],
    summary="Admin accounts below you, in your area; removed ones have is_active false",
    responses={**SIGNED_IN, 403: {"description": "Not a taluka, district or super admin"}},
)
async def list_sub_admins(
    role: Optional[SubAdminRole] = Query(None),
    page: PageParams = Depends(get_page_params),
    caller: User = Depends(require_manager),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[PageResponse[UserResponse]]:
    return ApiResponse(
        data=await admin_account_service.list_sub_admins(session, caller, page, role=role)
    )


@router.post(
    "/admins",
    response_model=ApiResponse[UserResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Create an admin below you, placed inside your area",
    responses={**SIGNED_IN, **PLACE_ERRORS},
)
async def create_sub_admin(
    body: SubAdminCreateRequest,
    caller: User = Depends(require_manager),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[UserResponse]:
    return ApiResponse(data=await admin_account_service.create_sub_admin(session, caller, body))


@router.patch(
    "/admins/{admin_id}",
    response_model=ApiResponse[UserResponse],
    summary="Change an admin below you: name, phone, email, role or place",
    responses={**SIGNED_IN, **PLACE_ERRORS, 404: {"description": "No such admin in your area"}},
)
async def update_sub_admin(
    admin_id: uuid.UUID,
    body: SubAdminUpdateRequest,
    caller: User = Depends(require_manager),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[UserResponse]:
    return ApiResponse(
        data=await admin_account_service.update_sub_admin(session, caller, admin_id, body)
    )


@router.post(
    "/admins/{admin_id}/reactivate",
    response_model=ApiResponse[UserResponse],
    summary="Undo removing an admin: they may sign in again",
    responses={
        **SIGNED_IN,
        403: {"description": "You may not remove this admin, so you may not reactivate them"},
        404: {"description": "No such admin"},
        409: {"description": "The admin is already active"},
        422: {"description": "Your own account"},
    },
)
async def reactivate_sub_admin(
    admin_id: uuid.UUID,
    caller: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[UserResponse]:
    return ApiResponse(
        data=await admin_account_service.reactivate_sub_admin(session, caller, admin_id)
    )


@router.patch(
    "/users/{user_id}/role",
    response_model=ApiResponse[UserResponse],
    summary="Change anyone's role but your own (super admin)",
    responses={
        **SIGNED_IN,
        403: {"description": "Not the super admin"},
        404: {"description": "No such active user"},
        422: {"description": "Your own role, or an unknown role"},
    },
)
async def change_role(
    user_id: uuid.UUID,
    body: UserRoleChangeRequest,
    caller: User = Depends(require_role_async(UserRole.ADMIN)),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[UserResponse]:
    return ApiResponse(data=await admin_account_service.change_role(session, caller, user_id, body))


@router.delete(
    "/users/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Deactivate an account for good; sessions end and a worker's tasks reopen",
    responses={
        **SIGNED_IN,
        403: {"description": "Not an admin, or the user is above you or outside your area"},
        404: {"description": "No such user"},
        422: {"description": "Your own account"},
    },
)
async def delete_user(
    user_id: uuid.UUID,
    caller: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> None:
    await admin_account_service.delete_user(session, caller, user_id)

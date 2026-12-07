"""``/api/v1/admin/announcements``: announcements admins post to their area."""

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import ADMIN_ROLES
from app.core.database import get_async_session
from app.core.deps import require_role_async
from app.core.pagination import PageParams, get_page_params
from app.models.user_model import User
from app.schemas.admin_announcement_schemas import (
    AdminAnnouncementResponse,
    AnnouncementCreateRequest,
    AnnouncementUpdateRequest,
)
from app.schemas.api_response_schemas import ApiResponse, PageResponse
from app.services import admin_announcement_service

router = APIRouter(prefix="/admin/announcements", tags=["Admin: announcements"])

require_admin = require_role_async(*ADMIN_ROLES)

ADMIN_ONLY: dict[int | str, dict[str, Any]] = {
    401: {"description": "Not signed in"},
    403: {"description": "Not an admin"},
}
OWN_ANNOUNCEMENT: dict[int | str, dict[str, Any]] = {
    **ADMIN_ONLY,
    403: {"description": "Not an admin, or not the author (the super admin may)"},
    404: {"description": "No such announcement"},
}


@router.post(
    "",
    response_model=ApiResponse[AdminAnnouncementResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Post an announcement to a place in your area; citizens there get a push",
    responses={
        **ADMIN_ONLY,
        403: {"description": "The place is outside your area, or state-wide and not super admin"},
        404: {"description": "No such ward, taluka or district"},
        422: {"description": "The place matching the scope is missing"},
    },
)
async def create_announcement(
    body: AnnouncementCreateRequest,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[AdminAnnouncementResponse]:
    announcement = await admin_announcement_service.create_announcement(session, admin, body)
    return ApiResponse(data=announcement, message="Posted. Citizens are notified shortly.")


@router.get(
    "",
    response_model=ApiResponse[PageResponse[AdminAnnouncementResponse]],
    summary="State-wide announcements and those for your area, newest first",
    responses=ADMIN_ONLY,
)
async def list_announcements(
    active_only: bool = Query(True, description="Leave out expired ones"),
    page: PageParams = Depends(get_page_params),
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[PageResponse[AdminAnnouncementResponse]]:
    announcements = await admin_announcement_service.list_for_admin(
        session, admin, page, active_only=active_only
    )
    return ApiResponse(data=announcements)


@router.patch(
    "/{announcement_id}",
    response_model=ApiResponse[AdminAnnouncementResponse],
    summary="Edit the text, expiry or map pin; nobody is notified again",
    responses={**OWN_ANNOUNCEMENT, 400: {"description": "No fields to change"}},
)
async def update_announcement(
    announcement_id: uuid.UUID,
    body: AnnouncementUpdateRequest,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[AdminAnnouncementResponse]:
    announcement = await admin_announcement_service.update_announcement(
        session, admin, announcement_id, body
    )
    return ApiResponse(data=announcement)


@router.delete(
    "/{announcement_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete an announcement",
    responses=OWN_ANNOUNCEMENT,
)
async def delete_announcement(
    announcement_id: uuid.UUID,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> None:
    await admin_announcement_service.delete_announcement(session, admin, announcement_id)

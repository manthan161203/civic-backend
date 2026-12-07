"""``/api/v1/me/notifications``: the signed-in user's notification inbox."""

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_async_session
from app.core.deps import get_current_user_async
from app.core.pagination import PageParams, get_page_params
from app.models.user_model import User
from app.schemas.api_response_schemas import ApiResponse, PageResponse
from app.schemas.notification_schemas import (
    NotificationCountResponse,
    NotificationResponse,
    NotificationsChangedResponse,
)
from app.services import notification_inbox_service

router = APIRouter(prefix="/me/notifications", tags=["Notifications"])

SIGNED_IN: dict[int | str, dict[str, Any]] = {401: {"description": "Not signed in"}}
OWN_NOTIFICATION: dict[int | str, dict[str, Any]] = {
    **SIGNED_IN,
    404: {"description": "No such notification of yours"},
}


@router.get(
    "",
    response_model=ApiResponse[PageResponse[NotificationResponse]],
    summary="Your notifications, newest first",
    responses=SIGNED_IN,
)
async def list_notifications(
    unread_only: bool = Query(False),
    page: PageParams = Depends(get_page_params),
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[PageResponse[NotificationResponse]]:
    notifications = await notification_inbox_service.list_notifications(
        session, current_user, page, unread_only=unread_only
    )
    return ApiResponse(data=notifications)


@router.get(
    "/count",
    response_model=ApiResponse[NotificationCountResponse],
    summary="How many notifications you have, and how many are unread",
    responses=SIGNED_IN,
)
async def count_notifications(
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[NotificationCountResponse]:
    return ApiResponse(
        data=await notification_inbox_service.count_notifications(session, current_user)
    )


@router.post(
    "/read-all",
    response_model=ApiResponse[NotificationsChangedResponse],
    summary="Mark every notification read",
    responses=SIGNED_IN,
)
async def mark_all_read(
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[NotificationsChangedResponse]:
    marked = await notification_inbox_service.mark_all_read(session, current_user)
    return ApiResponse(data=NotificationsChangedResponse(count=marked))


@router.post(
    "/{notification_id}/read",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Mark one notification read",
    responses=OWN_NOTIFICATION,
)
async def mark_read(
    notification_id: uuid.UUID,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> None:
    await notification_inbox_service.mark_read(session, current_user, notification_id)


@router.delete(
    "/{notification_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete one notification",
    responses=OWN_NOTIFICATION,
)
async def delete_notification(
    notification_id: uuid.UUID,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> None:
    await notification_inbox_service.delete_notification(session, current_user, notification_id)


@router.delete(
    "",
    response_model=ApiResponse[NotificationsChangedResponse],
    summary="Delete every notification",
    responses=SIGNED_IN,
)
async def delete_all_notifications(
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[NotificationsChangedResponse]:
    deleted = await notification_inbox_service.delete_all(session, current_user)
    return ApiResponse(data=NotificationsChangedResponse(count=deleted))

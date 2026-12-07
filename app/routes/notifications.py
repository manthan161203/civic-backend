"""
Notification Routes (legacy paths)
==================================
Adapters over ``app/services/notification_inbox_service.py``, which
``/api/v1/me/notifications`` also serves. They keep the old shapes: a bare list, and the
small dicts below. Every query is limited to the caller's own notifications.
"""

import uuid
from typing import List

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_async_session
from app.core.deps import get_current_user_async
from app.core.exceptions import ResourceNotFoundError
from app.core.pagination import PageParams
from app.models.user_model import User
from app.schemas.notification_schemas import NotificationCountResponse, NotificationResponse
from app.services import notification_inbox_service

router = APIRouter(prefix="/me/notifications", tags=["Notifications"])


@router.get(
    "",
    response_model=List[NotificationResponse],
    summary="Legacy: use GET /api/v1/me/notifications",
)
async def list_notifications(
    unread_only: bool = Query(False, description="Return only unread notifications"),
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> List[NotificationResponse]:
    notifications = await notification_inbox_service.list_notifications(
        session, current_user, PageParams(page=page, size=size), unread_only=unread_only
    )
    return notifications.items


@router.post(
    "/read-all",
    response_model=dict,
    summary="Legacy: use POST /api/v1/me/notifications/read-all",
)
async def mark_all_read(
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    return {"marked_read": await notification_inbox_service.mark_all_read(session, current_user)}


@router.post(
    "/{notification_id}/read",
    response_model=dict,
    summary="Legacy: use POST /api/v1/me/notifications/{notification_id}/read",
)
async def mark_as_read(
    notification_id: uuid.UUID,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    # The old path answered ok for any id, and the app relies on that; /api/v1 answers 404.
    try:
        await notification_inbox_service.mark_read(session, current_user, notification_id)
    except ResourceNotFoundError:
        pass
    return {"ok": True}


@router.delete(
    "/{notification_id}",
    response_model=dict,
    summary="Legacy: use DELETE /api/v1/me/notifications/{notification_id}",
)
async def delete_notification(
    notification_id: uuid.UUID,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    await notification_inbox_service.delete_notification(session, current_user, notification_id)
    return {"deleted": True}


@router.delete(
    "",
    response_model=dict,
    summary="Legacy: use DELETE /api/v1/me/notifications",
)
async def delete_all_notifications(
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    return {"deleted": await notification_inbox_service.delete_all(session, current_user)}


@router.get(
    "/count",
    response_model=NotificationCountResponse,
    summary="Legacy: use GET /api/v1/me/notifications/count",
)
async def notification_count(
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> NotificationCountResponse:
    return await notification_inbox_service.count_notifications(session, current_user)

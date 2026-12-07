"""The signed-in user's notification inbox: list, count, mark read, delete.

Sending notifications stays in ``notification_service``. Every query here is limited to
the caller's own notifications.
"""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ResourceNotFoundError
from app.core.pagination import PageParams, build_page
from app.models.user_model import User
from app.repositories.notification_repository import NotificationRepository
from app.schemas.api_response_schemas import PageResponse
from app.schemas.notification_schemas import NotificationCountResponse, NotificationResponse


async def list_notifications(
    session: AsyncSession, user: User, page: PageParams, *, unread_only: bool = False
) -> PageResponse[NotificationResponse]:
    repository = NotificationRepository(session)
    notifications, total = await repository.list_page(
        repository.select_inbox(user.id, unread_only=unread_only),
        offset=page.offset,
        limit=page.size,
    )
    return build_page(
        [NotificationResponse.model_validate(notification) for notification in notifications],
        total,
        page,
    )


async def count_notifications(session: AsyncSession, user: User) -> NotificationCountResponse:
    unread, total = await NotificationRepository(session).count(user.id)
    return NotificationCountResponse(unread=unread, total=total)


async def mark_read(session: AsyncSession, user: User, notification_id: uuid.UUID) -> None:
    if not await NotificationRepository(session).mark_read(user.id, notification_id):
        raise ResourceNotFoundError("Notification", notification_id)
    await session.commit()


async def mark_all_read(session: AsyncSession, user: User) -> int:
    marked = await NotificationRepository(session).mark_all_read(user.id)
    await session.commit()
    return marked


async def delete_notification(
    session: AsyncSession, user: User, notification_id: uuid.UUID
) -> None:
    if not await NotificationRepository(session).delete_one(user.id, notification_id):
        raise ResourceNotFoundError("Notification", notification_id)
    await session.commit()


async def delete_all(session: AsyncSession, user: User) -> int:
    deleted = await NotificationRepository(session).delete_all(user.id)
    await session.commit()
    return deleted

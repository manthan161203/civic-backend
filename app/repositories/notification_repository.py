"""A user's in-app notifications. Never commits."""

import uuid
from typing import Any

from sqlalchemy import Select, delete, func, select, update

from app.models.notification_model import Notification
from app.repositories.base_repository import BaseRepository


class NotificationRepository(BaseRepository[Notification]):
    model = Notification

    def select_inbox(self, user_id: uuid.UUID, *, unread_only: bool) -> Select[Any]:
        statement = select(Notification).where(Notification.user_id == user_id)
        if unread_only:
            statement = statement.where(Notification.is_read.is_(False))
        return statement.order_by(Notification.created_at.desc(), Notification.id.desc())

    async def count(self, user_id: uuid.UUID) -> tuple[int, int]:
        """Unread and total notifications, in one query."""
        row = (
            await self.session.execute(
                select(func.count().filter(Notification.is_read.is_(False)), func.count()).where(
                    Notification.user_id == user_id
                )
            )
        ).one()
        return int(row[0]), int(row[1])

    async def mark_read(self, user_id: uuid.UUID, notification_id: uuid.UUID) -> bool:
        found_id = await self.session.scalar(
            update(Notification)
            .where(Notification.id == notification_id, Notification.user_id == user_id)
            .values(is_read=True)
            .returning(Notification.id)
        )
        return found_id is not None

    async def mark_all_read(self, user_id: uuid.UUID) -> int:
        marked = await self.session.scalars(
            update(Notification)
            .where(Notification.user_id == user_id, Notification.is_read.is_(False))
            .values(is_read=True)
            .returning(Notification.id)
        )
        return len(marked.all())

    async def delete_one(self, user_id: uuid.UUID, notification_id: uuid.UUID) -> bool:
        found_id = await self.session.scalar(
            delete(Notification)
            .where(Notification.id == notification_id, Notification.user_id == user_id)
            .returning(Notification.id)
        )
        return found_id is not None

    async def delete_all(self, user_id: uuid.UUID) -> int:
        deleted = await self.session.scalars(
            delete(Notification).where(Notification.user_id == user_id).returning(Notification.id)
        )
        return len(deleted.all())

"""Messages between admins. Never commits."""

import uuid
from typing import Any, Optional

from sqlalchemy import Select, func, select, update
from sqlalchemy.orm import selectinload

from app.models.admin_message_model import AdminMessage
from app.repositories.base_repository import BaseRepository


def _with_people() -> Select[Any]:
    return select(AdminMessage).options(
        selectinload(AdminMessage.sender), selectinload(AdminMessage.receiver)
    )


class AdminMessageRepository(BaseRepository[AdminMessage]):
    model = AdminMessage

    def select_inbox(self, admin_id: uuid.UUID, *, unread_only: bool) -> Select[Any]:
        statement = _with_people().where(AdminMessage.receiver_id == admin_id)
        if unread_only:
            statement = statement.where(AdminMessage.is_read.is_(None))
        return statement.order_by(AdminMessage.created_at.desc(), AdminMessage.id)

    def select_sent(self, admin_id: uuid.UUID) -> Select[Any]:
        return (
            _with_people()
            .where(AdminMessage.sender_id == admin_id)
            .order_by(AdminMessage.created_at.desc(), AdminMessage.id)
        )

    async def count_unread(self, admin_id: uuid.UUID) -> int:
        count = await self.session.scalar(
            select(func.count()).where(
                AdminMessage.receiver_id == admin_id, AdminMessage.is_read.is_(None)
            )
        )
        return int(count or 0)

    async def find_with_people(self, message_id: uuid.UUID) -> Optional[AdminMessage]:
        return await self.session.scalar(
            _with_people()
            .where(AdminMessage.id == message_id)
            .execution_options(populate_existing=True)
        )

    async def mark_read(self, message_id: uuid.UUID, receiver_id: uuid.UUID) -> None:
        await self.session.execute(
            update(AdminMessage)
            .where(
                AdminMessage.id == message_id,
                AdminMessage.receiver_id == receiver_id,
                AdminMessage.is_read.is_(None),
            )
            .values(is_read=func.now())
        )

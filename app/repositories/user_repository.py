"""Queries for user accounts. Never commits; the calling service does."""

import uuid
from typing import Optional

from sqlalchemy import select

from app.models.user import User
from app.repositories.base_repository import BaseRepository


class UserRepository(BaseRepository[User]):
    model = User

    async def find_active_by_id(self, user_id: uuid.UUID | str) -> Optional[User]:
        return await self.session.scalar(
            select(User).where(User.id == user_id, User.is_active.is_(True))
        )

    async def find_by_phone(self, phone: str) -> Optional[User]:
        return await self.session.scalar(select(User).where(User.phone == phone))

    async def find_by_email(self, email: str) -> Optional[User]:
        return await self.session.scalar(select(User).where(User.email == email))

    async def find_by_google_id(self, google_id: str) -> Optional[User]:
        return await self.session.scalar(select(User).where(User.google_id == google_id))

    async def find_by_aadhar_hash(self, aadhar_hash: str) -> Optional[User]:
        return await self.session.scalar(select(User).where(User.aadhar_hash == aadhar_hash))

    async def is_phone_taken(
        self, phone: str, *, except_user_id: Optional[uuid.UUID] = None
    ) -> bool:
        statement = select(User.id).where(User.phone == phone)
        if except_user_id is not None:
            statement = statement.where(User.id != except_user_id)
        return await self.session.scalar(statement.limit(1)) is not None

    async def is_email_taken(
        self, email: str, *, except_user_id: Optional[uuid.UUID] = None
    ) -> bool:
        statement = select(User.id).where(User.email == email)
        if except_user_id is not None:
            statement = statement.where(User.id != except_user_id)
        return await self.session.scalar(statement.limit(1)) is not None

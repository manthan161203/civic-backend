"""Queries for user accounts. Never commits; the calling service does."""

import uuid
from collections.abc import Sequence
from typing import Optional

from sqlalchemy import select

from app.constants.enums import UserRole
from app.core.deps import user_scope_filter
from app.models.user_model import User
from app.repositories.base_repository import BaseRepository
from app.utils.geo_math import BoundingBox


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

    async def list_active_citizens_in_box(self, box: BoundingBox) -> Sequence[User]:
        """Active citizens whose saved home falls inside ``box``; the caller checks the exact radius."""
        rows = await self.session.scalars(
            select(User).where(
                User.role == UserRole.CITIZEN,
                User.is_active.is_(True),
                User.latitude.between(box.min_latitude, box.max_latitude),
                User.longitude.between(box.min_longitude, box.max_longitude),
            )
        )
        return rows.all()

    async def list_active_super_admins(self) -> Sequence[User]:
        rows = await self.session.scalars(
            select(User).where(User.role == UserRole.ADMIN, User.is_active.is_(True))
        )
        return rows.all()

    async def is_inside_scope_of(self, user_id: uuid.UUID, admin: User) -> bool:
        """Whether the user's recorded place lies inside the admin's jurisdiction."""
        found_id = await self.session.scalar(
            select(User.id).where(User.id == user_id, *user_scope_filter(admin))
        )
        return found_id is not None

    async def find_active_worker(self, user_id: uuid.UUID) -> Optional[User]:
        return await self.session.scalar(
            select(User).where(
                User.id == user_id, User.role == UserRole.WORKER, User.is_active.is_(True)
            )
        )

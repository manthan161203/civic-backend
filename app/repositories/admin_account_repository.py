"""Admin accounts below the caller, and any user an admin acts on. Never commits."""

import uuid
from typing import Any, Optional

from sqlalchemy import Select, select

from app.constants.enums import UserRole
from app.core.deps import user_scope_filter
from app.models.user_model import User
from app.repositories.base_repository import BaseRepository

SUB_ADMIN_ROLES = (UserRole.WARD_ADMIN, UserRole.TALUKA_ADMIN, UserRole.DISTRICT_ADMIN)


class AdminAccountRepository(BaseRepository[User]):
    model = User

    def select_sub_admins(self, admin: User, *, role: Optional[str] = None) -> Select[Any]:
        statement = select(User).where(User.role.in_(SUB_ADMIN_ROLES), *user_scope_filter(admin))
        if role:
            statement = statement.where(User.role == role)
        return statement.order_by(User.created_at.desc(), User.id)

    async def find_for_update(
        self, user_id: uuid.UUID, *, roles: Optional[tuple[str, ...]] = None
    ) -> Optional[User]:
        statement = select(User).where(User.id == user_id)
        if roles is not None:
            statement = statement.where(User.role.in_(roles))
        return await self.session.scalar(
            statement.with_for_update().execution_options(populate_existing=True)
        )

"""Override grants and their audit trail. Never commits."""

import uuid
from typing import Any, Optional

from sqlalchemy import func, or_, select

from app.models.admin_override_log_model import AdminOverrideLog
from app.models.admin_override_model import AdminOverride
from app.models.user_model import User
from app.repositories.base_repository import AnySelect, BaseRepository


class AdminOverrideRepository(BaseRepository[AdminOverride]):
    model = AdminOverride

    def select_live(self, *, admin_id: Optional[uuid.UUID] = None) -> AnySelect:
        """Grants not revoked and not expired, newest first, with the grantee's name."""
        statement = (
            select(AdminOverride, User.name)
            .outerjoin(User, User.id == AdminOverride.granted_to_admin_id)
            .where(
                AdminOverride.revoked_at.is_(None),
                or_(
                    AdminOverride.override_until.is_(None),
                    AdminOverride.override_until > func.now(),
                ),
            )
        )
        if admin_id is not None:
            statement = statement.where(AdminOverride.granted_to_admin_id == admin_id)
        return statement.order_by(AdminOverride.created_at.desc(), AdminOverride.id)

    async def list_rows(self, statement: AnySelect, *, offset: int, limit: int):
        total = await self.session.scalar(
            select(func.count()).select_from(statement.order_by(None).subquery())
        )
        rows = await self.session.execute(statement.offset(offset).limit(limit))
        return rows.all(), int(total or 0)

    async def find_for_update(self, override_id: uuid.UUID) -> Optional[AdminOverride]:
        return await self.session.scalar(
            select(AdminOverride)
            .where(AdminOverride.id == override_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )

    async def find_place_names(
        self, place_ids_by_model: dict[Any, set[uuid.UUID]]
    ) -> dict[uuid.UUID, str]:
        """The names of the wards, talukas and districts asked for, by id; one query per level."""
        names: dict[uuid.UUID, str] = {}
        for model, place_ids in place_ids_by_model.items():
            if place_ids:
                rows = await self.session.execute(
                    select(model.id, model.name).where(model.id.in_(place_ids))
                )
                names.update({place_id: name for place_id, name in rows.all()})
        return names

    def select_log(self, *, admin_id: Optional[uuid.UUID] = None) -> AnySelect:
        """Audit entries, newest first, with the admin's name."""
        statement = select(AdminOverrideLog, User.name).outerjoin(
            User, User.id == AdminOverrideLog.admin_id
        )
        if admin_id is not None:
            statement = statement.where(AdminOverrideLog.admin_id == admin_id)
        return statement.order_by(AdminOverrideLog.created_at.desc(), AdminOverrideLog.id)

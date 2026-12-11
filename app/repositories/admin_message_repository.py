"""Messages between admins. Never commits."""

import uuid
from typing import Any, Optional

from sqlalchemy import ColumnElement, Select, and_, func, or_, select, update
from sqlalchemy.orm import selectinload

from app.constants.enums import UserRole
from app.core.deps import user_scope_filter
from app.models.admin_message_model import AdminMessage
from app.models.location_model import District, Taluka, Ward
from app.models.user_model import User
from app.repositories.base_repository import BaseRepository

# Admin roles from the top down; an admin writes to every admin below them in their area.
ADMIN_ROLES_TOP_DOWN = (
    UserRole.ADMIN,
    UserRole.DISTRICT_ADMIN,
    UserRole.TALUKA_ADMIN,
    UserRole.WARD_ADMIN,
)


def _with_people() -> Select[Any]:
    return select(AdminMessage).options(
        selectinload(AdminMessage.sender), selectinload(AdminMessage.receiver)
    )


def _recipient_condition(
    admin: User, *, taluka_id: Optional[uuid.UUID], district_id: Optional[uuid.UUID]
) -> ColumnElement[bool]:
    """Active admins ``admin`` may write to, never themselves: the chain above them (the
    admins of their taluka and district, every super admin) and every admin below them in
    their area (``user_scope_filter``, override grants included).

    ``taluka_id`` and ``district_id`` are the places above the admin's own, resolved by the
    service (a ward admin often has only a ward recorded).
    """
    rank = ADMIN_ROLES_TOP_DOWN.index(UserRole(admin.role))
    reachable: list[ColumnElement[bool]] = [User.role == UserRole.ADMIN]
    if district_id is not None and rank >= ADMIN_ROLES_TOP_DOWN.index(UserRole.DISTRICT_ADMIN):
        reachable.append(
            and_(User.role == UserRole.DISTRICT_ADMIN, User.district_id == district_id)
        )
    if taluka_id is not None and rank >= ADMIN_ROLES_TOP_DOWN.index(UserRole.TALUKA_ADMIN):
        reachable.append(and_(User.role == UserRole.TALUKA_ADMIN, User.taluka_id == taluka_id))
    roles_below = ADMIN_ROLES_TOP_DOWN[rank + 1 :]
    if roles_below:
        reachable.append(and_(User.role.in_(roles_below), *user_scope_filter(admin)))
    return and_(User.is_active.is_(True), User.id != admin.id, or_(*reachable))


class AdminMessageRepository(BaseRepository[AdminMessage]):
    model = AdminMessage

    async def list_recipients(
        self, admin: User, *, taluka_id: Optional[uuid.UUID], district_id: Optional[uuid.UUID]
    ) -> list[tuple[User, Optional[str], Optional[str], Optional[str]]]:
        """Each recipient with the names of their ward, taluka and district."""
        rows = await self.session.execute(
            select(User, Ward.name, Taluka.name, District.name)
            .outerjoin(Ward, Ward.id == User.ward_id)
            .outerjoin(Taluka, Taluka.id == User.taluka_id)
            .outerjoin(District, District.id == User.district_id)
            .where(_recipient_condition(admin, taluka_id=taluka_id, district_id=district_id))
            .order_by(User.name, User.id)
        )
        # Outer joins: a recipient without a place gets None for its name.
        return [(user, ward, taluka, district) for user, ward, taluka, district in rows.all()]

    async def may_write_to(
        self,
        admin: User,
        receiver_id: uuid.UUID,
        *,
        taluka_id: Optional[uuid.UUID],
        district_id: Optional[uuid.UUID],
    ) -> bool:
        """Whether ``receiver_id`` is one of the admin's recipients, or an active admin who
        wrote to them (a reply always reaches its sender)."""
        has_written_to_admin = User.id.in_(
            select(AdminMessage.sender_id).where(AdminMessage.receiver_id == admin.id)
        )
        found_id = await self.session.scalar(
            select(User.id).where(
                User.id == receiver_id,
                or_(
                    _recipient_condition(admin, taluka_id=taluka_id, district_id=district_id),
                    and_(
                        User.is_active.is_(True),
                        User.role.in_(ADMIN_ROLES_TOP_DOWN),
                        has_written_to_admin,
                    ),
                ),
            )
        )
        return found_id is not None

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

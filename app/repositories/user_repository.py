"""Queries for user accounts. Never commits; the calling service does."""

import uuid
from collections.abc import Sequence
from typing import Optional

from sqlalchemy import ColumnElement, and_, func, or_, select, update

from app.constants.auth import SETUP_LOCK_KEY, SETUP_LOCK_NAMESPACE

from app.constants.enums import UserRole
from app.core.deps import user_scope_filter
from app.models.location_model import Taluka, Ward
from app.models.user_model import User
from app.repositories.base_repository import BaseRepository
from app.utils.geo_math import BoundingBox


def admins_over_ward_filter(ward_id: Optional[uuid.UUID]) -> ColumnElement[bool]:
    """Users who are admins over the ward: its ward admin, the admins of its taluka and
    district, and the super admins; without a ward, only the super admins.

    A plain condition, so the sync code of the jobs and of auto-assignment uses the same rule
    as the async services.
    """
    covering: list[ColumnElement[bool]] = [User.role == UserRole.ADMIN]
    if ward_id is not None:
        taluka_id = select(Ward.taluka_id).where(Ward.id == ward_id).scalar_subquery()
        district_id = (
            select(Taluka.district_id)
            .join(Ward, Ward.taluka_id == Taluka.id)
            .where(Ward.id == ward_id)
            .scalar_subquery()
        )
        covering += [
            and_(User.role == UserRole.WARD_ADMIN, User.ward_id == ward_id),
            and_(User.role == UserRole.TALUKA_ADMIN, User.taluka_id == taluka_id),
            and_(User.role == UserRole.DISTRICT_ADMIN, User.district_id == district_id),
        ]
    return or_(*covering)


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

    async def has_any_super_admin(self) -> bool:
        """Whether a super admin exists, active or not: deactivating the only one must not
        reopen first-run setup."""
        found = await self.session.scalar(
            select(User.id).where(User.role == UserRole.ADMIN).limit(1)
        )
        return found is not None

    async def lock_first_admin_setup(self) -> None:
        """Make a second setup request wait until this transaction ends, so two parallel
        requests cannot both find no admin and both create one."""
        await self.session.execute(
            select(func.pg_advisory_xact_lock(SETUP_LOCK_NAMESPACE, SETUP_LOCK_KEY))
        )

    async def list_active_admins_over_ward(self, ward_id: Optional[uuid.UUID]) -> Sequence[User]:
        """The ward's admin, its taluka's and district's admins, and the super admins.

        Without a ward only the super admins cover the place.
        """
        rows = await self.session.scalars(
            select(User).where(User.is_active.is_(True), admins_over_ward_filter(ward_id))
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

    async def clear_push_token(self, user_id: uuid.UUID) -> None:
        await self.session.execute(update(User).where(User.id == user_id).values(fcm_token=None))

    async def release_push_token(self, fcm_token: str, *, keep_user_id: uuid.UUID) -> None:
        """Take the device token off every other account, which signed in on this phone before."""
        await self.session.execute(
            update(User)
            .where(User.fcm_token == fcm_token, User.id != keep_user_id)
            .values(fcm_token=None)
        )

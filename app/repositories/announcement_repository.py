"""Announcements as readers and admins see them. Never commits."""

import uuid
from collections.abc import Collection, Sequence
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import Select, and_, func, or_, select

from app.constants.enums import AnnouncementScope, UserRole
from app.core.deps import apply_admin_scope
from app.models.announcement_model import Announcement
from app.models.user_model import User
from app.models.location_model import Ward
from app.repositories.base_repository import AnySelect, BaseRepository


class AnnouncementRepository(BaseRepository[Announcement]):
    model = Announcement

    def select_live_for_places(
        self,
        now: datetime,
        *,
        ward_ids: Collection[uuid.UUID],
        taluka_ids: Collection[uuid.UUID],
        district_ids: Collection[uuid.UUID],
    ) -> AnySelect:
        """Unexpired announcements for the whole state or for any of the places, newest first,
        each with its ward's name.

        Each place matches only an announcement of its own scope. A ward announcement also
        carries its taluka and district, so matching any id showed it to the whole district,
        and a taluka one to the whole district too (B84). The hourly push
        (``announcement_push_job``) picks its recipients by scope the same way.
        """
        audiences = [Announcement.scope == AnnouncementScope.STATE]
        if ward_ids:
            audiences.append(
                and_(
                    Announcement.scope == AnnouncementScope.WARD,
                    Announcement.ward_id.in_(ward_ids),
                )
            )
        if taluka_ids:
            audiences.append(
                and_(
                    Announcement.scope == AnnouncementScope.TALUKA,
                    Announcement.taluka_id.in_(taluka_ids),
                )
            )
        if district_ids:
            audiences.append(
                and_(
                    Announcement.scope == AnnouncementScope.DISTRICT,
                    Announcement.district_id.in_(district_ids),
                )
            )
        return (
            select(Announcement, Ward.name)
            .outerjoin(Ward, Ward.id == Announcement.ward_id)
            .where(
                or_(Announcement.expires_at.is_(None), Announcement.expires_at > now),
                or_(*audiences),
            )
            .order_by(Announcement.created_at.desc(), Announcement.id.desc())
        )

    async def list_page_with_ward_names(
        self, statement: AnySelect, *, offset: int, limit: int
    ) -> tuple[Sequence[Any], int]:
        """One page of (announcement, ward name) rows and the total they would return."""
        total = await self.session.scalar(
            select(func.count()).select_from(statement.order_by(None).subquery())
        )
        rows = await self.session.execute(statement.offset(offset).limit(limit))
        return rows.all(), int(total or 0)

    def select_for_admin(
        self,
        admin: User,
        *,
        own_taluka_id: Optional[uuid.UUID],
        own_district_id: Optional[uuid.UUID],
        live_at: Optional[datetime],
    ) -> Select[Any]:
        """Announcements an admin manages or receives, newest first.

        The super admin sees all. Anyone else sees state-wide ones, those placed in their
        area (``apply_admin_scope``, override grants included), and those aimed at their own
        taluka or district from above. With ``live_at`` expired ones are left out.
        """
        statement = select(Announcement)
        if admin.role != UserRole.ADMIN:
            in_area = apply_admin_scope(select(Announcement.id), admin, Announcement)
            audiences = [
                Announcement.scope == "state",
                Announcement.id.in_(in_area.scalar_subquery()),
            ]
            if own_taluka_id is not None:
                audiences.append(
                    and_(Announcement.scope == "taluka", Announcement.taluka_id == own_taluka_id)
                )
            if own_district_id is not None:
                audiences.append(
                    and_(
                        Announcement.scope == "district",
                        Announcement.district_id == own_district_id,
                    )
                )
            statement = statement.where(or_(*audiences))
        if live_at is not None:
            statement = statement.where(
                or_(Announcement.expires_at.is_(None), Announcement.expires_at > live_at)
            )
        return statement.order_by(Announcement.created_at.desc(), Announcement.id)

    async def find_for_update(self, announcement_id: uuid.UUID) -> Optional[Announcement]:
        return await self.session.scalar(
            select(Announcement)
            .where(Announcement.id == announcement_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )

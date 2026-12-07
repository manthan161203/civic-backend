"""Announcements as readers see them. Never commits. Admin writes stay in the admin routes
until that domain moves (roadmap P4, admin 3)."""

import uuid
from collections.abc import Collection, Sequence
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import Select, func, or_, select

from app.models.announcement_model import Announcement
from app.models.location_model import Taluka, Ward
from app.repositories.base_repository import BaseRepository


class AnnouncementRepository(BaseRepository[Announcement]):
    model = Announcement

    def select_live_for_places(
        self,
        now: datetime,
        *,
        ward_ids: Collection[uuid.UUID],
        taluka_ids: Collection[uuid.UUID],
        district_ids: Collection[uuid.UUID],
    ) -> Select[Any]:
        """Unexpired announcements for the whole state or for any of the places, newest first,
        each with its ward's name."""
        audiences = [Announcement.scope == "state"]
        if ward_ids:
            audiences.append(Announcement.ward_id.in_(ward_ids))
        if taluka_ids:
            audiences.append(Announcement.taluka_id.in_(taluka_ids))
        if district_ids:
            audiences.append(Announcement.district_id.in_(district_ids))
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
        self, statement: Select[Any], *, offset: int, limit: int
    ) -> tuple[Sequence[Any], int]:
        """One page of (announcement, ward name) rows and the total they would return."""
        total = await self.session.scalar(
            select(func.count()).select_from(statement.order_by(None).subquery())
        )
        rows = await self.session.execute(statement.offset(offset).limit(limit))
        return rows.all(), int(total or 0)

    async def find_ward_place(self, ward_id: uuid.UUID) -> Optional[tuple[uuid.UUID, uuid.UUID]]:
        """The ward's taluka and district, or None for an unknown ward."""
        row = (
            await self.session.execute(
                select(Ward.taluka_id, Taluka.district_id)
                .join(Taluka, Taluka.id == Ward.taluka_id)
                .where(Ward.id == ward_id)
            )
        ).first()
        return (row[0], row[1]) if row is not None else None

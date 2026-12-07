"""Queries for districts, talukas and wards. Never commits; the location service does."""

import uuid
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, Optional

from sqlalchemy import delete, false, or_, select
from sqlalchemy.orm import selectinload

from app.models.location_model import District, Taluka, Ward
from app.repositories.base_repository import BaseRepository
from app.utils.geo_math import BoundingBox

if TYPE_CHECKING:
    from app.models.user_model import User


class DistrictRepository(BaseRepository[District]):
    model = District

    async def list_all(self) -> Sequence[District]:
        rows = await self.session.scalars(select(District).order_by(District.name))
        return rows.all()

    async def list_tree(self) -> Sequence[District]:
        """Every district with its talukas and their wards loaded, in two extra queries."""
        rows = await self.session.scalars(
            select(District)
            .options(selectinload(District.talukas).selectinload(Taluka.wards))
            .order_by(District.name)
        )
        return rows.all()

    async def find_by_name(self, name: str, state_name: str) -> Optional[District]:
        return await self.session.scalar(
            select(District).where(District.name == name, District.state_name == state_name)
        )

    async def list_matching(self, name_pattern: str, limit: int) -> Sequence[District]:
        rows = await self.session.scalars(
            select(District)
            .where(District.name.ilike(name_pattern))
            .order_by(District.name)
            .limit(limit)
        )
        return rows.all()

    async def delete_by_id(self, district_id: uuid.UUID) -> None:
        """Delete in SQL so Postgres cascades to talukas and wards without loading them."""
        await self.session.execute(delete(District).where(District.id == district_id))


class TalukaRepository(BaseRepository[Taluka]):
    model = Taluka

    async def list_in_district(self, district_id: uuid.UUID) -> Sequence[Taluka]:
        rows = await self.session.scalars(
            select(Taluka).where(Taluka.district_id == district_id).order_by(Taluka.name)
        )
        return rows.all()

    async def find_by_name(self, district_id: uuid.UUID, name: str) -> Optional[Taluka]:
        return await self.session.scalar(
            select(Taluka).where(Taluka.district_id == district_id, Taluka.name == name)
        )

    async def list_matching(
        self, name_pattern: str, limit: int, district_id: Optional[uuid.UUID]
    ) -> Sequence[tuple[Taluka, District]]:
        statement = (
            select(Taluka, District)
            .join(District, Taluka.district_id == District.id)
            .where(Taluka.name.ilike(name_pattern))
        )
        if district_id:
            statement = statement.where(Taluka.district_id == district_id)
        result = await self.session.execute(statement.order_by(Taluka.name).limit(limit))
        return [(taluka, district) for taluka, district in result.all()]

    async def delete_by_id(self, taluka_id: uuid.UUID) -> None:
        """Delete in SQL so Postgres cascades to the wards without loading them."""
        await self.session.execute(delete(Taluka).where(Taluka.id == taluka_id))


class WardRepository(BaseRepository[Ward]):
    model = Ward

    async def find_place_ids(self, ward_id: uuid.UUID) -> Optional[tuple[uuid.UUID, uuid.UUID]]:
        """The ward's taluka and district ids, or None for an unknown ward."""
        row = (
            await self.session.execute(
                select(Ward.taluka_id, Taluka.district_id)
                .join(Taluka, Taluka.id == Ward.taluka_id)
                .where(Ward.id == ward_id)
            )
        ).first()
        return (row[0], row[1]) if row is not None else None

    async def is_in_admin_scope(self, ward_id: uuid.UUID, admin: "User") -> bool:
        """Whether the ward lies inside the admin's district, taluka or ward."""
        from app.core.deps import DENY_ALL, get_admin_scope_filter, granted_ward_ids

        scope = get_admin_scope_filter(admin)
        if not scope:
            return await self.session.get(Ward, ward_id) is not None
        own_area: Any = false()
        if "ward_id" in scope:
            own_area = Ward.id == scope["ward_id"]
        elif "taluka_id" in scope:
            own_area = Ward.taluka_id == scope["taluka_id"]
        elif "district_id" in scope and not scope.get(DENY_ALL):
            own_area = Taluka.district_id == scope["district_id"]
        found_id = await self.session.scalar(
            select(Ward.id)
            .join(Taluka, Taluka.id == Ward.taluka_id)
            .where(Ward.id == ward_id, or_(own_area, Ward.id.in_(granted_ward_ids(admin.id))))
        )
        return found_id is not None

    async def list_in_taluka(self, taluka_id: uuid.UUID) -> Sequence[Ward]:
        rows = await self.session.scalars(
            select(Ward).where(Ward.taluka_id == taluka_id).order_by(Ward.ward_number)
        )
        return rows.all()

    async def find_by_number(self, taluka_id: uuid.UUID, ward_number: int) -> Optional[Ward]:
        return await self.session.scalar(
            select(Ward).where(Ward.taluka_id == taluka_id, Ward.ward_number == ward_number)
        )

    async def list_matching(
        self,
        name_pattern: str,
        limit: int,
        district_id: Optional[uuid.UUID],
        taluka_id: Optional[uuid.UUID],
    ) -> Sequence[tuple[Ward, Taluka, District]]:
        statement = (
            select(Ward, Taluka, District)
            .join(Taluka, Ward.taluka_id == Taluka.id)
            .join(District, Taluka.district_id == District.id)
            .where(Ward.name.ilike(name_pattern))
        )
        if taluka_id:
            statement = statement.where(Ward.taluka_id == taluka_id)
        elif district_id:
            statement = statement.where(Taluka.district_id == district_id)
        result = await self.session.execute(statement.order_by(Ward.name).limit(limit))
        return [(ward, taluka, district) for ward, taluka, district in result.all()]

    async def list_with_centroid_in(self, box: BoundingBox) -> Sequence[Ward]:
        """Wards whose centroid falls inside ``box``; the caller checks the exact radius."""
        rows = await self.session.scalars(
            select(Ward).where(
                Ward.centroid_lat.between(box.min_latitude, box.max_latitude),
                Ward.centroid_lon.between(box.min_longitude, box.max_longitude),
            )
        )
        return rows.all()

    async def delete_by_id(self, ward_id: uuid.UUID) -> None:
        await self.session.execute(delete(Ward).where(Ward.id == ward_id))

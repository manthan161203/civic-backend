"""Geofences, their broadcasts, and the people inside a circle. Never commits."""

import uuid
from collections.abc import Sequence
from typing import Any, Optional

from sqlalchemy import Select, select
from sqlalchemy.orm import selectinload

from app.constants.enums import UserRole
from app.core.deps import apply_admin_scope, user_scope_filter
from app.models.geofence_alert_model import GeofenceAlert
from app.models.geofence_model import Geofence
from app.models.user_model import User
from app.repositories.base_repository import BaseRepository
from app.utils.geo_math import BoundingBox


class GeofenceRepository(BaseRepository[Geofence]):
    model = Geofence

    def select_in_scope(self, admin: User) -> Select[Any]:
        """Zones in the admin's area (override grants included), newest first.

        A zone with no place is state-level: only the super admin sees it.
        """
        statement = select(Geofence).options(selectinload(Geofence.created_by))
        return apply_admin_scope(statement, admin, Geofence).order_by(
            Geofence.created_at.desc(), Geofence.id.desc()
        )

    async def find_in_scope(
        self, admin: User, geofence_id: uuid.UUID, *, for_update: bool = False
    ) -> Optional[Geofence]:
        statement = apply_admin_scope(
            select(Geofence)
            .options(selectinload(Geofence.created_by))
            .where(Geofence.id == geofence_id),
            admin,
            Geofence,
        )
        if for_update:
            statement = statement.with_for_update(of=Geofence).execution_options(
                populate_existing=True
            )
        return await self.session.scalar(statement)

    async def list_near_in_scope(
        self, admin: User, box: BoundingBox, *, excluding_id: Optional[uuid.UUID] = None
    ) -> Sequence[Geofence]:
        """Zones in the admin's area whose centre lies in the box."""
        statement = select(Geofence).where(
            Geofence.latitude.between(box.min_latitude, box.max_latitude),
            Geofence.longitude.between(box.min_longitude, box.max_longitude),
        )
        if excluding_id is not None:
            statement = statement.where(Geofence.id != excluding_id)
        rows = await self.session.scalars(apply_admin_scope(statement, admin, Geofence))
        return rows.all()

    async def list_workers_in_box(
        self, admin: User, box: BoundingBox, *, limit: int
    ) -> Sequence[User]:
        """Active workers in the admin's area whose last reported location is in the box."""
        statement = select(User).where(
            User.role == UserRole.WORKER,
            User.is_active.is_(True),
            User.latitude.between(box.min_latitude, box.max_latitude),
            User.longitude.between(box.min_longitude, box.max_longitude),
            *user_scope_filter(admin),
        )
        rows = await self.session.scalars(statement.limit(limit))
        return rows.all()

    async def list_broadcast_candidates(
        self, admin: User, box: BoundingBox, *, limit: int
    ) -> Sequence[User]:
        """Active citizens and workers with a device, in the admin's area and in the box."""
        statement = select(User).where(
            User.role.in_([UserRole.CITIZEN, UserRole.WORKER]),
            User.is_active.is_(True),
            User.fcm_token.is_not(None),
            User.latitude.between(box.min_latitude, box.max_latitude),
            User.longitude.between(box.min_longitude, box.max_longitude),
            *user_scope_filter(admin),
        )
        rows = await self.session.scalars(statement.order_by(User.id).limit(limit))
        return rows.all()

    def select_alerts(self, geofence_id: uuid.UUID) -> Select[Any]:
        return (
            select(GeofenceAlert)
            .options(selectinload(GeofenceAlert.sent_by))
            .where(GeofenceAlert.geofence_id == geofence_id)
            .order_by(GeofenceAlert.created_at.desc(), GeofenceAlert.id.desc())
        )

"""The wards a citizen follows. Never commits."""

import uuid
from collections.abc import Sequence
from typing import Any, Optional

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert

from app.models.location_model import Ward
from app.models.user_model import User
from app.models.ward_subscription_model import WardSubscription
from app.repositories.base_repository import BaseRepository


class WardSubscriptionRepository(BaseRepository[WardSubscription]):
    model = WardSubscription

    async def list_with_wards(self, user_id: uuid.UUID) -> Sequence[Any]:
        """(subscription, ward name, ward number) rows, oldest subscription first."""
        rows = await self.session.execute(
            select(WardSubscription, Ward.name, Ward.ward_number)
            .outerjoin(Ward, Ward.id == WardSubscription.ward_id)
            .where(WardSubscription.user_id == user_id)
            .order_by(WardSubscription.created_at, WardSubscription.id)
        )
        return rows.all()

    async def list_ward_ids(self, user_id: uuid.UUID) -> list[uuid.UUID]:
        rows = await self.session.scalars(
            select(WardSubscription.ward_id).where(WardSubscription.user_id == user_id)
        )
        return list(rows.all())

    async def lock_subscriber(self, user_id: uuid.UUID) -> None:
        """Hold the citizen's row, so their subscriptions change one request at a time."""
        await self.session.execute(select(User.id).where(User.id == user_id).with_for_update())

    async def count(self, user_id: uuid.UUID) -> int:
        total = await self.session.scalar(
            select(func.count()).where(WardSubscription.user_id == user_id)
        )
        return int(total or 0)

    async def find(self, user_id: uuid.UUID, ward_id: uuid.UUID) -> Optional[WardSubscription]:
        return await self.session.scalar(
            select(WardSubscription).where(
                WardSubscription.user_id == user_id, WardSubscription.ward_id == ward_id
            )
        )

    async def add(self, user_id: uuid.UUID, ward_id: uuid.UUID) -> bool:
        """Subscribe; False when the subscription already existed."""
        inserted_id = await self.session.scalar(
            insert(WardSubscription)
            .values(id=uuid.uuid4(), user_id=user_id, ward_id=ward_id)
            .on_conflict_do_nothing(constraint="uq_ward_subscription")
            .returning(WardSubscription.id)
        )
        return inserted_id is not None

    async def remove(self, user_id: uuid.UUID, ward_id: uuid.UUID) -> bool:
        removed_id = await self.session.scalar(
            delete(WardSubscription)
            .where(WardSubscription.user_id == user_id, WardSubscription.ward_id == ward_id)
            .returning(WardSubscription.id)
        )
        return removed_id is not None

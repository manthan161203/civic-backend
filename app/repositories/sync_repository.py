"""Which offline actions a user has already applied. Never commits."""

import uuid
from collections.abc import Collection
from typing import Optional

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert

from app.models.synced_action_model import SyncedAction
from app.repositories.base_repository import BaseRepository


class SyncRepository(BaseRepository[SyncedAction]):
    model = SyncedAction

    async def find_applied(
        self, user_id: uuid.UUID, client_ids: Collection[str]
    ) -> dict[str, Optional[uuid.UUID]]:
        """client id -> the resource it created, for the actions already applied."""
        rows = await self.session.execute(
            select(SyncedAction.client_id, SyncedAction.resource_id).where(
                SyncedAction.user_id == user_id, SyncedAction.client_id.in_(client_ids)
            )
        )
        return {client_id: resource_id for client_id, resource_id in rows.all()}

    async def claim(self, user_id: uuid.UUID, client_id: str, action: str) -> bool:
        """Record the action as applied, in the transaction that applies it. False when a
        parallel batch claimed it first (that batch's commit is waited for)."""
        claimed = await self.session.scalar(
            insert(SyncedAction)
            .values(id=uuid.uuid4(), user_id=user_id, client_id=client_id, action=action)
            .on_conflict_do_nothing(constraint="uq_synced_action")
            .returning(SyncedAction.id)
        )
        return claimed is not None

    async def set_resource(
        self, user_id: uuid.UUID, client_id: str, resource_id: uuid.UUID
    ) -> None:
        await self.session.execute(
            update(SyncedAction)
            .where(SyncedAction.user_id == user_id, SyncedAction.client_id == client_id)
            .values(resource_id=resource_id)
        )

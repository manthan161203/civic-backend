"""Squads and the workers in them. Never commits."""

import uuid
from collections.abc import Collection, Sequence
from typing import Optional

from sqlalchemy import select

from app.constants.enums import UserRole
from app.core.deps import user_scope_filter
from app.models.issue_squad_model import IssueSquad
from app.models.user_model import User
from app.repositories.base_repository import BaseRepository


class SquadRepository(BaseRepository[IssueSquad]):
    model = IssueSquad

    async def find_by_issue(self, issue_id: uuid.UUID) -> Optional[IssueSquad]:
        return await self.session.scalar(select(IssueSquad).where(IssueSquad.issue_id == issue_id))

    async def find_active_worker_ids_in_scope(
        self, worker_ids: Collection[uuid.UUID], admin: User
    ) -> set[uuid.UUID]:
        """Which of ``worker_ids`` are active workers whose recorded place is in the admin's area."""
        rows = await self.session.scalars(
            select(User.id).where(
                User.id.in_(worker_ids),
                User.role == UserRole.WORKER,
                User.is_active.is_(True),
                *user_scope_filter(admin),
            )
        )
        return set(rows.all())

    async def list_people(self, user_ids: Collection[uuid.UUID]) -> Sequence[User]:
        rows = await self.session.scalars(select(User).where(User.id.in_(user_ids)))
        return rows.all()

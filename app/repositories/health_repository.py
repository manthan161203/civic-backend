"""Probes and consistency counts for the health endpoints. Never commits."""

from sqlalchemy import func, select

from app.models.issue_model import Issue
from app.models.user_model import User
from app.repositories.base_repository import BaseRepository


class HealthRepository(BaseRepository[Issue]):
    model = Issue

    async def ping(self) -> None:
        await self.session.execute(select(1))

    async def count_assigned_to_missing_workers(self) -> int:
        count = await self.session.scalar(
            select(func.count(Issue.id)).where(
                Issue.assigned_worker_id.is_not(None),
                ~select(User.id).where(User.id == Issue.assigned_worker_id).exists(),
            )
        )
        return int(count or 0)

    async def count_deleted_without_a_time(self) -> int:
        count = await self.session.scalar(
            select(func.count(Issue.id)).where(
                Issue.is_deleted.is_(True), Issue.deleted_at.is_(None)
            )
        )
        return int(count or 0)

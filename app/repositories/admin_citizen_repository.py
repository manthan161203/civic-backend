"""Citizens inside an admin's area (``user_scope_filter``). Never commits."""

import uuid
from collections.abc import Sequence
from typing import Any, Optional

from sqlalchemy import Select, func, or_, select

from app.constants.enums import UserRole
from app.constants.issues import FINISHED_ISSUE_STATUSES, OPEN_ISSUE_STATUSES
from app.core.deps import user_scope_filter
from app.models.issue_model import Issue
from app.models.user_model import User
from app.repositories.base_repository import BaseRepository


class AdminCitizenRepository(BaseRepository[User]):
    model = User

    def _select_in_scope(self, admin: User) -> Select[Any]:
        return select(User).where(User.role == UserRole.CITIZEN, *user_scope_filter(admin))

    def select_citizens(
        self, admin: User, *, ward: Optional[str] = None, search: Optional[str] = None
    ) -> Select[Any]:
        statement = self._select_in_scope(admin)
        if ward:
            statement = statement.where(User.ward == ward)
        if search and search.strip():
            pattern = f"%{search.strip()}%"
            statement = statement.where(
                or_(User.name.ilike(pattern), User.phone.ilike(pattern), User.email.ilike(pattern))
            )
        return statement.order_by(User.created_at.desc(), User.id)

    async def find_in_scope(
        self, citizen_id: uuid.UUID, admin: User, *, for_update: bool = False
    ) -> Optional[User]:
        statement = self._select_in_scope(admin).where(User.id == citizen_id)
        if for_update:
            statement = statement.with_for_update().execution_options(populate_existing=True)
        return await self.session.scalar(statement)

    async def count_reported(self, citizen_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, int]:
        if not citizen_ids:
            return {}
        rows = await self.session.execute(
            select(Issue.reporter_id, func.count())
            .where(Issue.reporter_id.in_(citizen_ids), Issue.is_deleted.is_(False))
            .group_by(Issue.reporter_id)
        )
        return {reporter_id: int(count) for reporter_id, count in rows.all()}

    async def count_issue_stats(self, citizen_id: uuid.UUID) -> tuple[int, int, int]:
        """Live issues the citizen reported: all, finished, still open."""
        row = (
            await self.session.execute(
                select(
                    func.count(),
                    func.count().filter(Issue.status.in_(FINISHED_ISSUE_STATUSES)),
                    func.count().filter(Issue.status.in_(OPEN_ISSUE_STATUSES)),
                ).where(Issue.reporter_id == citizen_id, Issue.is_deleted.is_(False))
            )
        ).one()
        return int(row[0]), int(row[1]), int(row[2])

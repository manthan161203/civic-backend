"""Disputes on issue resolutions. Never commits."""

import uuid
from collections.abc import Sequence
from typing import Any, Optional

from sqlalchemy import Select, func, select, type_coerce, update
from sqlalchemy.dialects.postgresql import JSONB, distinct_on

from app.constants.enums import ACTIVE_DISPUTE_STATUSES
from app.models.dispute_model import Dispute
from app.models.issue_model import Issue
from app.models.user_model import User
from app.repositories.base_repository import BaseRepository
from app.services.issue_access_service import restrict_to_readable_issues


class DisputeRepository(BaseRepository[Dispute]):
    model = Dispute

    def select_in_scope(self, admin: User, *, status: Optional[str] = None) -> Select[Any]:
        """Disputes on issues the admin may open, newest first."""
        readable_issue_ids = restrict_to_readable_issues(select(Issue.id), admin)
        statement = select(Dispute).where(Dispute.issue_id.in_(readable_issue_ids))
        if status:
            statement = statement.where(Dispute.status == status)
        return statement.order_by(Dispute.created_at.desc(), Dispute.id.desc())

    async def find_in_scope_for_update(
        self, dispute_id: uuid.UUID, admin: User
    ) -> Optional[Dispute]:
        readable_issue_ids = restrict_to_readable_issues(select(Issue.id), admin)
        return await self.session.scalar(
            select(Dispute)
            .where(Dispute.id == dispute_id, Dispute.issue_id.in_(readable_issue_ids))
            .with_for_update()
            .execution_options(populate_existing=True)
        )

    async def has_active(self, issue_id: uuid.UUID) -> bool:
        found_id = await self.session.scalar(
            select(Dispute.id).where(
                Dispute.issue_id == issue_id, Dispute.status.in_(ACTIVE_DISPUTE_STATUSES)
            )
        )
        return found_id is not None

    async def find_active_by_citizen(
        self, issue_id: uuid.UUID, citizen_id: uuid.UUID
    ) -> Optional[Dispute]:
        return await self.session.scalar(
            select(Dispute).where(
                Dispute.issue_id == issue_id,
                Dispute.citizen_id == citizen_id,
                Dispute.status.in_(ACTIVE_DISPUTE_STATUSES),
            )
        )

    async def list_for_issue(self, issue_id: uuid.UUID) -> Sequence[Dispute]:
        rows = await self.session.scalars(
            select(Dispute).where(Dispute.issue_id == issue_id).order_by(Dispute.created_at.desc())
        )
        return rows.all()

    async def find_latest_for_issues(
        self, issue_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, Dispute]:
        """The newest dispute on each of ``issue_ids`` that has one, in one query."""
        if not issue_ids:
            return {}
        rows = await self.session.scalars(
            select(Dispute)
            .where(Dispute.issue_id.in_(issue_ids))
            .ext(distinct_on(Dispute.issue_id))
            .order_by(Dispute.issue_id, Dispute.created_at.desc(), Dispute.id.desc())
        )
        return {dispute.issue_id: dispute for dispute in rows.all()}

    async def append_photos(
        self, dispute_id: uuid.UUID, urls: list[str], *, max_photos: int
    ) -> Optional[Dispute]:
        """Add ``urls`` in one statement, so parallel uploads keep each other's photos; None when
        the dispute is no longer active or the photos would pass ``max_photos``."""
        return await self.session.scalar(
            update(Dispute)
            .where(
                Dispute.id == dispute_id,
                Dispute.status.in_(ACTIVE_DISPUTE_STATUSES),
                func.jsonb_array_length(Dispute.photos) + len(urls) <= max_photos,
            )
            .values(photos=Dispute.photos.op("||")(type_coerce(urls, JSONB)))
            .returning(Dispute)
            .execution_options(populate_existing=True)
        )

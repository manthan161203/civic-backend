"""Complaints about workers. Never commits.

An admin sees the complaints about workers inside their jurisdiction, matched through the
worker's ward, taluka or district (``user_scope_filter``), as the legacy list did.
"""

import uuid
from collections.abc import Iterable
from typing import Any, Optional

from sqlalchemy import Select, func, select, type_coerce, update
from sqlalchemy.dialects.postgresql import JSONB

from app.constants.enums import ACTIVE_COMPLAINT_STATUSES
from app.core.deps import user_scope_filter
from app.models.user_model import User
from app.models.worker_complaint_model import WorkerComplaint
from app.repositories.base_repository import BaseRepository


def _workers_in_scope(admin: User) -> Select[Any]:
    return select(User.id).where(*user_scope_filter(admin))


class WorkerComplaintRepository(BaseRepository[WorkerComplaint]):
    model = WorkerComplaint

    def select_filed_by(self, citizen_id: uuid.UUID) -> Select[Any]:
        return (
            select(WorkerComplaint)
            .where(WorkerComplaint.citizen_id == citizen_id)
            .order_by(WorkerComplaint.created_at.desc(), WorkerComplaint.id.desc())
        )

    def select_in_scope(
        self,
        admin: User,
        *,
        status: Optional[str] = None,
        worker_id: Optional[uuid.UUID] = None,
    ) -> Select[Any]:
        statement = select(WorkerComplaint).where(
            WorkerComplaint.worker_id.in_(_workers_in_scope(admin))
        )
        if status:
            statement = statement.where(WorkerComplaint.status == status)
        if worker_id:
            statement = statement.where(WorkerComplaint.worker_id == worker_id)
        return statement.order_by(WorkerComplaint.created_at.desc(), WorkerComplaint.id.desc())

    async def find_in_scope_for_update(
        self, complaint_id: uuid.UUID, admin: User
    ) -> Optional[WorkerComplaint]:
        return await self.session.scalar(
            select(WorkerComplaint)
            .where(
                WorkerComplaint.id == complaint_id,
                WorkerComplaint.worker_id.in_(_workers_in_scope(admin)),
            )
            .with_for_update(of=WorkerComplaint)
            .execution_options(populate_existing=True)
        )

    async def find_filed_by(
        self, complaint_id: uuid.UUID, citizen_id: uuid.UUID
    ) -> Optional[WorkerComplaint]:
        return await self.session.scalar(
            select(WorkerComplaint).where(
                WorkerComplaint.id == complaint_id, WorkerComplaint.citizen_id == citizen_id
            )
        )

    async def has_active_on_issue(self, citizen_id: uuid.UUID, issue_id: uuid.UUID) -> bool:
        found_id = await self.session.scalar(
            select(WorkerComplaint.id).where(
                WorkerComplaint.citizen_id == citizen_id,
                WorkerComplaint.issue_id == issue_id,
                WorkerComplaint.status.in_(ACTIVE_COMPLAINT_STATUSES),
            )
        )
        return found_id is not None

    async def append_photos(
        self, complaint_id: uuid.UUID, urls: list[str], *, max_photos: int
    ) -> Optional[WorkerComplaint]:
        """Add ``urls`` in one statement, so parallel uploads keep each other's photos; None
        when the complaint is decided or the photos would pass ``max_photos``."""
        return await self.session.scalar(
            update(WorkerComplaint)
            .where(
                WorkerComplaint.id == complaint_id,
                WorkerComplaint.status.in_(ACTIVE_COMPLAINT_STATUSES),
                func.jsonb_array_length(WorkerComplaint.photos) + len(urls) <= max_photos,
            )
            .values(photos=WorkerComplaint.photos.op("||")(type_coerce(urls, JSONB)))
            .returning(WorkerComplaint)
            .execution_options(populate_existing=True)
        )

    async def count_by_status(self, worker_id: uuid.UUID) -> dict[str, int]:
        rows = await self.session.execute(
            select(WorkerComplaint.status, func.count())
            .where(WorkerComplaint.worker_id == worker_id)
            .group_by(WorkerComplaint.status)
        )
        return {status: int(count) for status, count in rows.all()}

    async def find_worker_names(
        self, worker_ids: Iterable[uuid.UUID]
    ) -> dict[uuid.UUID, Optional[str]]:
        rows = await self.session.execute(
            select(User.id, User.name).where(User.id.in_(set(worker_ids)))
        )
        return {user_id: name for user_id, name in rows.all()}

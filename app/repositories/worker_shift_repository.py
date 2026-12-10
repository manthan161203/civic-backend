"""A worker's weekly shifts, one per day of the week. Never commits."""

import uuid
from collections.abc import Sequence

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from app.models.worker_shift_model import WorkerShift
from app.repositories.base_repository import BaseRepository


class WorkerShiftRepository(BaseRepository[WorkerShift]):
    model = WorkerShift

    async def list_active(self, worker_id: uuid.UUID) -> Sequence[WorkerShift]:
        rows = await self.session.scalars(
            select(WorkerShift)
            .where(WorkerShift.worker_id == worker_id, WorkerShift.is_active.is_(True))
            .order_by(WorkerShift.day_of_week)
        )
        return rows.all()

    async def upsert(
        self, worker_id: uuid.UUID, day_of_week: int, start_time: str, end_time: str
    ) -> WorkerShift:
        """Set the day's shift in one statement. Two saves of the same day at once used to
        both insert, and the second hit the unique key as a 500."""
        statement = (
            insert(WorkerShift)
            .values(
                id=uuid.uuid4(),
                worker_id=worker_id,
                day_of_week=day_of_week,
                start_time=start_time,
                end_time=end_time,
                is_active=True,
            )
            .on_conflict_do_update(
                constraint="uq_worker_shift_day",
                set_={"start_time": start_time, "end_time": end_time, "is_active": True},
            )
            .returning(WorkerShift)
            .execution_options(populate_existing=True)
        )
        return (await self.session.execute(statement)).scalar_one()

    async def delete_day(self, worker_id: uuid.UUID, day_of_week: int) -> bool:
        deleted_id = await self.session.scalar(
            delete(WorkerShift)
            .where(WorkerShift.worker_id == worker_id, WorkerShift.day_of_week == day_of_week)
            .returning(WorkerShift.id)
        )
        return deleted_id is not None

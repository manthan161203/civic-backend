"""
WorkerShift Model — Worker weekly shift schedule
=================================================
One shift per worker per day of the week (0 = Monday … 6 = Sunday), as local "HH:MM"
wall-clock times. An end at or before the start runs past midnight
(``app/utils/shift_schedule.py``). Auto-assignment prefers workers on shift.
"""

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class WorkerShift(Base):
    __tablename__ = "worker_shifts"
    __table_args__ = (UniqueConstraint("worker_id", "day_of_week", name="uq_worker_shift_day"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    worker_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    day_of_week: Mapped[int] = mapped_column(Integer, nullable=False)
    start_time: Mapped[str] = mapped_column(String(5), nullable=False)
    end_time: Mapped[str] = mapped_column(String(5), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    worker = relationship("User")

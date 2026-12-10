"""A worker's own settings: availability, live location and weekly shifts.

- ``is_online`` (the app is connected) and ``is_available`` (taking new tasks) are set
  through one call; auto-assignment needs both.
- A shift is set per day in one upsert, so two saves of the same day no longer end in a
  500, and a shift may cross midnight (the worker app always offered it; the API refused
  any end before the start).
"""

from datetime import datetime
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ResourceNotFoundError
from app.core.logger import get_logger
from app.core.time import now_utc
from app.models.user_model import User
from app.models.worker_shift_model import WorkerShift
from app.repositories.worker_shift_repository import WorkerShiftRepository
from app.schemas.worker_schemas import (
    WEEKDAY_NAMES,
    WorkerAvailabilityRequest,
    WorkerAvailabilityResponse,
    WorkerLocationRequest,
    WorkerLocationResponse,
    WorkerShiftRequest,
    WorkerShiftResponse,
)
from app.utils.shift_schedule import crosses_midnight

logger = get_logger(__name__)


def to_shift_response(shift: WorkerShift) -> WorkerShiftResponse:
    return WorkerShiftResponse(
        id=shift.id,
        day_of_week=shift.day_of_week,
        day_name=WEEKDAY_NAMES[shift.day_of_week],
        start_time=shift.start_time,
        end_time=shift.end_time,
        crosses_midnight=crosses_midnight(shift.start_time, shift.end_time),
    )


async def update_availability(
    session: AsyncSession, worker: User, request: WorkerAvailabilityRequest
) -> WorkerAvailabilityResponse:
    if request.is_online is not None:
        worker.is_online = request.is_online
    if request.is_available is not None:
        worker.is_available = request.is_available
    response = WorkerAvailabilityResponse(
        worker_id=worker.id, is_online=worker.is_online, is_available=worker.is_available
    )
    await session.commit()
    logger.info(
        "Worker %s is now online=%s available=%s",
        worker.id,
        response.is_online,
        response.is_available,
    )
    return response


async def update_location(
    session: AsyncSession,
    worker: User,
    request: WorkerLocationRequest,
    *,
    recorded_at: Optional[datetime] = None,
) -> WorkerLocationResponse:
    """Store the worker's position. ``recorded_at`` dates a fix taken offline; a fix older
    than the one already stored is ignored, so a late sync cannot move a worker back."""
    updated_at = recorded_at or now_utc()
    if (
        worker.location_updated_at is not None
        and worker.latitude is not None
        and worker.longitude is not None
        and updated_at < worker.location_updated_at
    ):
        await session.commit()
        return WorkerLocationResponse(
            latitude=worker.latitude,
            longitude=worker.longitude,
            updated_at=worker.location_updated_at,
        )
    worker.latitude = request.latitude
    worker.longitude = request.longitude
    worker.location_updated_at = updated_at
    await session.commit()
    return WorkerLocationResponse(
        latitude=request.latitude, longitude=request.longitude, updated_at=updated_at
    )


async def list_shifts(session: AsyncSession, worker: User) -> list[WorkerShiftResponse]:
    shifts = await WorkerShiftRepository(session).list_active(worker.id)
    return [to_shift_response(shift) for shift in shifts]


async def set_shift(
    session: AsyncSession, worker: User, day_of_week: int, request: WorkerShiftRequest
) -> WorkerShiftResponse:
    shift = await WorkerShiftRepository(session).upsert(
        worker.id, day_of_week, request.start_time, request.end_time
    )
    response = to_shift_response(shift)
    await session.commit()
    return response


async def delete_shift(session: AsyncSession, worker: User, day_of_week: int) -> None:
    if not await WorkerShiftRepository(session).delete_day(worker.id, day_of_week):
        raise ResourceNotFoundError("Shift", WEEKDAY_NAMES[day_of_week])
    await session.commit()

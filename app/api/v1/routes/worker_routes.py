"""``/api/v1/workers/me``: the signed-in worker's availability, location and shifts."""

from typing import Any

from fastapi import APIRouter, Depends, Path, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import UserRole
from app.core.database import get_async_session
from app.core.deps import require_role_async
from app.models.user_model import User
from app.schemas.api_response_schemas import ApiResponse
from app.schemas.worker_schemas import (
    WorkerAvailabilityRequest,
    WorkerAvailabilityResponse,
    WorkerLocationRequest,
    WorkerLocationResponse,
    WorkerShiftRequest,
    WorkerShiftResponse,
)
from app.services import worker_service

router = APIRouter(prefix="/workers/me", tags=["Worker settings"])

require_worker = require_role_async(UserRole.WORKER)

WORKER_ONLY: dict[int | str, dict[str, Any]] = {
    401: {"description": "Not signed in"},
    403: {"description": "Not a worker"},
}
DAY_OF_WEEK = Path(..., ge=0, le=6, description="0 = Monday … 6 = Sunday")


@router.put(
    "/availability",
    response_model=ApiResponse[WorkerAvailabilityResponse],
    summary="Go online or offline, or pause new tasks; auto-assignment needs both on",
    responses={**WORKER_ONLY, 422: {"description": "Neither flag was sent"}},
)
async def update_availability(
    body: WorkerAvailabilityRequest,
    worker: User = Depends(require_worker),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[WorkerAvailabilityResponse]:
    return ApiResponse(data=await worker_service.update_availability(session, worker, body))


@router.put(
    "/location",
    response_model=ApiResponse[WorkerLocationResponse],
    summary="The worker's live GPS position, used to route new tasks",
    responses={**WORKER_ONLY, 422: {"description": "Latitude or longitude out of range"}},
)
async def update_location(
    body: WorkerLocationRequest,
    worker: User = Depends(require_worker),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[WorkerLocationResponse]:
    return ApiResponse(data=await worker_service.update_location(session, worker, body))


@router.get(
    "/shifts",
    response_model=ApiResponse[list[WorkerShiftResponse]],
    summary="The worker's weekly shifts, Monday first",
    responses=WORKER_ONLY,
)
async def list_shifts(
    worker: User = Depends(require_worker),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[list[WorkerShiftResponse]]:
    return ApiResponse(data=await worker_service.list_shifts(session, worker))


@router.put(
    "/shifts/{day_of_week}",
    response_model=ApiResponse[WorkerShiftResponse],
    summary="Set the shift for one day; an end before the start runs past midnight",
    responses={
        **WORKER_ONLY,
        422: {"description": "Not HH:MM, equal times, a day outside 0-6, or over 12 hours"},
    },
)
async def set_shift(
    body: WorkerShiftRequest,
    day_of_week: int = DAY_OF_WEEK,
    worker: User = Depends(require_worker),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[WorkerShiftResponse]:
    return ApiResponse(data=await worker_service.set_shift(session, worker, day_of_week, body))


@router.delete(
    "/shifts/{day_of_week}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove the shift for one day",
    responses={**WORKER_ONLY, 404: {"description": "No shift on that day"}},
)
async def delete_shift(
    day_of_week: int = DAY_OF_WEEK,
    worker: User = Depends(require_worker),
    session: AsyncSession = Depends(get_async_session),
) -> None:
    await worker_service.delete_shift(session, worker, day_of_week)

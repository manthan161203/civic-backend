"""
Worker Routes (legacy paths)
============================
Adapters over ``worker_task_service`` and ``worker_service``, which ``/api/v1/workers/me``
also serves, and ``leaderboard_service`` for the leaderboard; they keep the old response
shapes.
"""

import uuid
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import IssueStatus, UserRole
from app.core.database import get_async_session
from app.core.deps import require_role_async
from app.core.logger import get_logger
from app.core.pagination import PageParams
from app.models.user_model import User
from app.schemas.issue_schemas import IssueResponse
from app.schemas.worker import TaskAcceptReject, WorkerStatusUpdate
from app.schemas.worker_schemas import (
    WorkerAvailabilityRequest,
    WorkerLocationRequest,
    WorkerLocationResponse,
)
from app.schemas.worker_task_schemas import WorkerTaskStatsResponse
from app.services import leaderboard_service, worker_service, worker_task_service
from app.services.issue_command_service import UploadedPhoto
from app.services.utils import validate_issue_status_filter

logger = get_logger("workers")

router = APIRouter(prefix="/workers", tags=["Workers"])

require_worker = require_role_async(UserRole.WORKER)

HISTORY_STATUSES = frozenset(
    {IssueStatus.ASSIGNED, IssueStatus.IN_PROGRESS, IssueStatus.RESOLVED, IssueStatus.CLOSED}
)


@router.put(
    "/status",
    response_model=dict,
    summary="Legacy: use PUT /api/v1/workers/me/availability",
)
async def update_worker_status(
    body: WorkerStatusUpdate,
    current_user: User = Depends(require_role_async(UserRole.WORKER, UserRole.ADMIN)),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    availability = await worker_service.update_availability(
        session, current_user, WorkerAvailabilityRequest(is_online=body.is_online)
    )
    return {"is_online": availability.is_online}


class WorkerLeaderboardRow(BaseModel):
    worker_id: str
    name: str
    ward: Optional[str] = None
    tasks_completed: int
    avg_rating: Optional[float] = None
    total_points: int
    level: int
    level_name: str
    is_me: bool
    rank: int


# The worker app's period tabs; the old path ignored them and always ranked all time.
PERIOD_DAYS = {"weekly": 7, "monthly": 30, "alltime": None}
WORKER_BOARD_ROWS = 100


@router.get(
    "/leaderboard",
    response_model=list[WorkerLeaderboardRow],
    summary="Legacy: use GET /api/v1/rewards/leaderboard?role=worker",
)
async def worker_leaderboard(
    period: Optional[str] = Query(None, description="weekly | monthly | alltime"),
    current_user: User = Depends(require_worker),
    session: AsyncSession = Depends(get_async_session),
) -> list[WorkerLeaderboardRow]:
    """The top workers by ledger points, and the caller's own row even below the top.

    "Points" here were tasks x rating with their own level tiers, and an unnamed
    worker showed as their phone number to every other worker (B21).
    """
    days = PERIOD_DAYS.get(period or "alltime")
    entries, _ = await leaderboard_service.list_leaderboard(
        session, UserRole.WORKER, offset=0, limit=WORKER_BOARD_ROWS, days=days
    )
    if all(entry.user_id != current_user.id for entry in entries):
        own_entry = await leaderboard_service.find_own_entry(session, current_user, days=days)
        if own_entry is not None:
            entries.append(own_entry)
    return [
        WorkerLeaderboardRow(
            worker_id=str(entry.user_id),
            name=entry.name,
            ward=entry.ward,
            tasks_completed=entry.tasks_completed,
            avg_rating=entry.avg_rating,
            total_points=entry.total_points,
            level=entry.level,
            level_name=entry.level_name,
            is_me=entry.user_id == current_user.id,
            rank=entry.rank,
        )
        for entry in entries
    ]


@router.get(
    "/tasks/history",
    response_model=list[IssueResponse],
    summary="Legacy: use GET /api/v1/workers/me/tasks/history",
)
async def get_task_history(
    page: int = Query(1, ge=1, description="Page number (1-indexed)"),
    size: int = Query(20, ge=1, le=100, description="Items per page"),
    status_filter: Optional[str] = Query(
        None,
        alias="status",
        description="Filter by status: assigned | in_progress | resolved | closed",
    ),
    current_user: User = Depends(require_worker),
    session: AsyncSession = Depends(get_async_session),
) -> list[IssueResponse]:
    validate_issue_status_filter(status_filter)
    # The old path quietly showed finished tasks for "open"; it still does.
    history_status = IssueStatus(status_filter) if status_filter in HISTORY_STATUSES else None
    history = await worker_task_service.list_task_history(
        session, current_user, PageParams(page=page, size=size), status=history_status
    )
    return history.items


@router.get(
    "/tasks",
    response_model=list[IssueResponse],
    summary="Legacy: use GET /api/v1/workers/me/tasks",
)
async def get_my_tasks(
    current_user: User = Depends(require_worker),
    session: AsyncSession = Depends(get_async_session),
) -> list[IssueResponse]:
    return await worker_task_service.list_active_tasks(session, current_user)


@router.post(
    "/tasks/{issue_id}/accept",
    response_model=IssueResponse,
    summary="Legacy: use POST /api/v1/workers/me/tasks/{issue_id}/accept",
)
async def accept_task(
    issue_id: uuid.UUID,
    current_user: User = Depends(require_worker),
    session: AsyncSession = Depends(get_async_session),
) -> IssueResponse:
    return await worker_task_service.accept_task(session, current_user, issue_id)


@router.post(
    "/tasks/{issue_id}/reject",
    response_model=IssueResponse,
    summary="Legacy: use POST /api/v1/workers/me/tasks/{issue_id}/reject",
)
async def reject_task(
    issue_id: uuid.UUID,
    body: TaskAcceptReject,
    current_user: User = Depends(require_worker),
    session: AsyncSession = Depends(get_async_session),
) -> IssueResponse:
    if body.action != "reject":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="action must be 'reject'"
        )
    return await worker_task_service.reject_task(session, current_user, issue_id, body.reason)


@router.post(
    "/tasks/{issue_id}/resolve",
    response_model=IssueResponse,
    summary="Legacy: use POST /api/v1/workers/me/tasks/{issue_id}/resolve",
)
async def resolve_task(
    issue_id: uuid.UUID,
    after_photo: UploadFile = File(...),
    resolution_notes: Optional[str] = Form(None),
    current_user: User = Depends(require_worker),
    session: AsyncSession = Depends(get_async_session),
) -> IssueResponse:
    photo = UploadedPhoto(
        filename=after_photo.filename or "photo",
        content_type=after_photo.content_type or "application/octet-stream",
        content=await after_photo.read(),
    )
    return await worker_task_service.resolve_task(
        session, current_user, issue_id, photo, resolution_notes
    )


@router.get(
    "/stats",
    response_model=WorkerTaskStatsResponse,
    summary="Legacy: use GET /api/v1/workers/me/stats",
)
async def get_worker_stats(
    current_user: User = Depends(require_worker),
    session: AsyncSession = Depends(get_async_session),
) -> WorkerTaskStatsResponse:
    return await worker_task_service.get_today_stats(session, current_user)


@router.put(
    "/location",
    response_model=WorkerLocationResponse,
    summary="Legacy: use PUT /api/v1/workers/me/location",
)
async def update_location(
    body: WorkerLocationRequest,
    current_user: User = Depends(require_worker),
    session: AsyncSession = Depends(get_async_session),
) -> WorkerLocationResponse:
    return await worker_service.update_location(session, current_user, body)


@router.post(
    "/tasks/{issue_id}/block",
    response_model=IssueResponse,
    summary="Legacy: use POST /api/v1/workers/me/tasks/{issue_id}/block",
)
async def block_task(
    issue_id: uuid.UUID,
    reason: str = Query(..., min_length=3, max_length=1000, description="Why the task is blocked"),
    current_user: User = Depends(require_worker),
    session: AsyncSession = Depends(get_async_session),
) -> IssueResponse:
    return await worker_task_service.block_task(session, current_user, issue_id, reason)

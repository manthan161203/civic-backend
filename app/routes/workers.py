"""
Worker Routes (legacy paths)
============================
The task endpoints are adapters over ``app/services/worker_task_service.py``, which
``/api/v1/workers/me`` also serves; they keep the old response shapes. Status, location
and the leaderboard move with their own domains (roadmap P4).
"""

import uuid
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.constants.enums import IssueStatus, UserRole
from app.core.database import get_async_session
from app.core.deps import require_role, require_role_async
from app.core.logger import get_logger
from app.core.pagination import PageParams
from app.core.time import now_utc
from app.database import get_db
from app.models.user_model import User
from app.schemas.issue_schemas import IssueResponse
from app.schemas.worker import LocationUpdate, TaskAcceptReject, WorkerStatusUpdate
from app.schemas.worker_task_schemas import WorkerTaskStatsResponse
from app.services import worker_task_service
from app.services.issue_command_service import UploadedPhoto
from app.services.utils import get_users_by_role, validate_issue_status_filter

logger = get_logger("workers")

router = APIRouter(prefix="/workers", tags=["Workers"])

require_worker = require_role_async(UserRole.WORKER)

HISTORY_STATUSES = frozenset(
    {IssueStatus.ASSIGNED, IssueStatus.IN_PROGRESS, IssueStatus.RESOLVED, IssueStatus.CLOSED}
)


@router.put("/status", response_model=dict)
def update_worker_status(
    body: WorkerStatusUpdate,
    current_user: User = Depends(require_role("worker", "admin")),
    db: Session = Depends(get_db),
):
    """Toggle worker online/offline availability.

    Workers must be online to receive new task assignments via auto-routing.

    **Roles**: worker, admin.

    Returns:
        ``{"is_online": true/false}``

    Raises:
        401: Not authenticated.
        403: User role is not worker or admin.
    """
    try:
        current_user.is_online = body.is_online
        db.commit()
    except Exception as e:
        logger.error(f"Error updating status for worker {current_user.id}: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to update status. Please try again.",
        )

    logger.info(
        f"Worker {current_user.id} status changed to {'online' if body.is_online else 'offline'}"
    )
    return {"is_online": current_user.is_online}


# NOTE: PUT /availability endpoint is defined in features.py with typed Pydantic model.


@router.get("/leaderboard", response_model=list[dict])
def worker_leaderboard(
    current_user: User = Depends(require_role("worker")),
    db: Session = Depends(get_db),
):
    """Get the worker leaderboard with the current worker's rank highlighted.

    Score formula: ``tasks_resolved * avg_rating`` (default rating = 3.0 if unrated).
    The response includes ``"is_me": true`` for the current worker's entry.

    **Roles**: worker.

    Returns:
        List of ``{"worker_id", "name", "ward", "tasks_resolved", "avg_rating", "score", "rank", "is_me"}``

    Raises:
        401: Not authenticated.
        403: Not a worker.
    """
    try:
        from sqlalchemy import func as _func
        from app.models.issue_model import Issue as _Issue

        # Single aggregated query instead of N+1 per-worker queries
        stats_q = (
            db.query(
                _Issue.assigned_worker_id,
                _func.count(_Issue.id).label("resolved"),
                _func.avg(_Issue.citizen_rating).label("avg_rating"),
            )
            .filter(_Issue.status.in_(["resolved", "closed"]))
            .group_by(_Issue.assigned_worker_id)
            .subquery()
        )

        workers = get_users_by_role("worker", db)
        worker_ids = {w.id for w in workers}

        # Fetch stats in one go
        stat_rows = (
            db.query(stats_q.c.assigned_worker_id, stats_q.c.resolved, stats_q.c.avg_rating)
            .filter(stats_q.c.assigned_worker_id.in_(worker_ids))
            .all()
        )
        stats_map = {row[0]: {"resolved": row[1], "avg_rating": row[2]} for row in stat_rows}

        board = []
        for w in workers:
            s = stats_map.get(w.id, {"resolved": 0, "avg_rating": None})
            resolved = s["resolved"] or 0
            avg_r = round(float(s["avg_rating"]), 2) if s["avg_rating"] else None
            total_points = round(resolved * (avg_r or 3.0), 1)

            # Simple level tiers based on tasks completed
            if resolved >= 100:
                level, level_name = 5, "Expert"
            elif resolved >= 50:
                level, level_name = 4, "Advanced"
            elif resolved >= 20:
                level, level_name = 3, "Skilled"
            elif resolved >= 5:
                level, level_name = 2, "Rookie"
            else:
                level, level_name = 1, "Newcomer"

            board.append(
                {
                    "worker_id": str(w.id),
                    "name": w.name or w.phone,
                    "ward": w.ward,
                    "tasks_completed": resolved,
                    "avg_rating": avg_r,
                    "total_points": total_points,
                    "level": level,
                    "level_name": level_name,
                    "is_me": w.id == current_user.id,
                }
            )

        board.sort(key=lambda x: x["total_points"], reverse=True)
        for i, entry in enumerate(board):
            entry["rank"] = i + 1
    except Exception as e:
        logger.error(f"Error fetching leaderboard: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to fetch leaderboard.",
        )

    return board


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


@router.put("/location", response_model=dict)
def update_location(
    body: LocationUpdate,
    current_user: User = Depends(require_role("worker")),
    db: Session = Depends(get_db),
):
    """Update the worker's live GPS location.

    Should be called periodically by the worker app (e.g. every 30-60 seconds)
    to enable geo-based task routing.

    **Roles**: worker.

    Returns:
        ``{"latitude", "longitude", "updated_at"}``

    Raises:
        401: Not authenticated.
        403: Not a worker.
    """
    try:
        current_user.latitude = body.latitude
        current_user.longitude = body.longitude
        current_user.location_updated_at = now_utc()
        db.commit()
    except Exception as e:
        logger.error(f"Error updating location for worker {current_user.id}: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to update location.",
        )

    return {
        "latitude": body.latitude,
        "longitude": body.longitude,
        "updated_at": current_user.location_updated_at,
    }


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

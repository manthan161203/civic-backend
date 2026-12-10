"""``/api/v1/workers/me``: the signed-in worker's tasks and their day."""

import uuid
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import IssueStatus, UserRole
from app.core.database import get_async_session
from app.core.deps import require_role_async
from app.core.pagination import PageParams, get_page_params
from app.models.user_model import User
from app.schemas.api_response_schemas import ApiResponse, PageResponse
from app.schemas.issue_schemas import IssueResponse
from app.schemas.worker_task_schemas import (
    TaskBlockRequest,
    TaskRejectRequest,
    WorkerTaskStatsResponse,
)
from app.services import worker_task_service
from app.services.issue_command_service import UploadedPhoto

router = APIRouter(prefix="/workers/me", tags=["Worker tasks"])

require_worker = require_role_async(UserRole.WORKER)

WORKER_ONLY: dict[int | str, dict[str, Any]] = {
    401: {"description": "Not signed in"},
    403: {"description": "Not a worker"},
}
TASK_CHANGE: dict[int | str, dict[str, Any]] = {
    **WORKER_ONLY,
    404: {"description": "No live task with this id is assigned to the worker"},
    409: {"description": "Someone else is changing this issue right now"},
}

HistoryStatus = Literal[
    IssueStatus.ASSIGNED, IssueStatus.IN_PROGRESS, IssueStatus.RESOLVED, IssueStatus.CLOSED
]


@router.get(
    "/tasks",
    response_model=ApiResponse[list[IssueResponse]],
    summary="The worker's assigned and in-progress tasks, most severe first",
    responses=WORKER_ONLY,
)
async def list_active_tasks(
    worker: User = Depends(require_worker),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[list[IssueResponse]]:
    return ApiResponse(data=await worker_task_service.list_active_tasks(session, worker))


@router.get(
    "/tasks/history",
    response_model=ApiResponse[PageResponse[IssueResponse]],
    summary="The worker's tasks in one status, or the finished ones; latest first",
    responses={**WORKER_ONLY, 422: {"description": "Unknown status"}},
)
async def list_task_history(
    status: Optional[HistoryStatus] = Query(None),
    page: PageParams = Depends(get_page_params),
    worker: User = Depends(require_worker),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[PageResponse[IssueResponse]]:
    return ApiResponse(
        data=await worker_task_service.list_task_history(session, worker, page, status=status)
    )


@router.get(
    "/stats",
    response_model=ApiResponse[WorkerTaskStatsResponse],
    summary="Tasks assigned and finished since local midnight, open tasks, and the rating",
    responses=WORKER_ONLY,
)
async def get_today_stats(
    worker: User = Depends(require_worker),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[WorkerTaskStatsResponse]:
    return ApiResponse(data=await worker_task_service.get_today_stats(session, worker))


@router.post(
    "/tasks/{issue_id}/accept",
    response_model=ApiResponse[IssueResponse],
    summary="Start work on an assigned task",
    responses={**TASK_CHANGE, 400: {"description": "The task is not assigned or in progress"}},
)
async def accept_task(
    issue_id: uuid.UUID,
    worker: User = Depends(require_worker),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[IssueResponse]:
    return ApiResponse(data=await worker_task_service.accept_task(session, worker, issue_id))


@router.post(
    "/tasks/{issue_id}/reject",
    response_model=ApiResponse[IssueResponse],
    summary="Hand a task back; it goes to the next best worker who has not refused it",
    responses={
        **TASK_CHANGE,
        400: {"description": "The task is not assigned or in progress"},
        422: {"description": "The reason is too long"},
    },
)
async def reject_task(
    issue_id: uuid.UUID,
    body: TaskRejectRequest,
    worker: User = Depends(require_worker),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[IssueResponse]:
    return ApiResponse(
        data=await worker_task_service.reject_task(session, worker, issue_id, body.reason)
    )


@router.post(
    "/tasks/{issue_id}/block",
    response_model=ApiResponse[IssueResponse],
    summary="Mark a task blocked and tell the admins over its ward",
    responses={
        **TASK_CHANGE,
        400: {"description": "The task is not assigned or in progress"},
        422: {"description": "The reason is missing, too short or too long"},
    },
)
async def block_task(
    issue_id: uuid.UUID,
    body: TaskBlockRequest,
    worker: User = Depends(require_worker),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[IssueResponse]:
    return ApiResponse(
        data=await worker_task_service.block_task(session, worker, issue_id, body.reason)
    )


@router.post(
    "/tasks/{issue_id}/resolve",
    response_model=ApiResponse[IssueResponse],
    summary="Resolve an in-progress task with an after-photo (multipart form)",
    responses={
        **TASK_CHANGE,
        400: {"description": "The task is not in progress"},
        409: {"description": "The task was reassigned or changed during the upload"},
        422: {"description": "Not an image, too large, or the photo limit is reached"},
        503: {"description": "Photo storage is unavailable"},
    },
)
async def resolve_task(
    issue_id: uuid.UUID,
    after_photo: UploadFile = File(...),
    resolution_notes: Optional[str] = Form(None, max_length=2000),
    worker: User = Depends(require_worker),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[IssueResponse]:
    photo = UploadedPhoto(
        filename=after_photo.filename or "photo",
        content_type=after_photo.content_type or "application/octet-stream",
        content=await after_photo.read(),
    )
    resolved = await worker_task_service.resolve_task(
        session, worker, issue_id, photo, resolution_notes
    )
    return ApiResponse(data=resolved, message="Task resolved. The reporter has been told.")

"""``/api/v1/admin``: complaints about workers inside the admin's jurisdiction."""

import uuid
from typing import Any, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import ADMIN_ROLES, ComplaintStatus
from app.core.database import get_async_session
from app.core.deps import require_role_async
from app.core.pagination import PageParams, get_page_params
from app.models.user_model import User
from app.schemas.api_response_schemas import ApiResponse, PageResponse
from app.schemas.worker_complaint_schemas import (
    WorkerComplaintResponse,
    WorkerComplaintReviewRequest,
    WorkerComplaintSummaryResponse,
)
from app.services import worker_complaint_service

router = APIRouter(prefix="/admin", tags=["Admin: worker complaints"])

require_admin = require_role_async(*ADMIN_ROLES)

ADMIN_ONLY: dict[int | str, dict[str, Any]] = {
    401: {"description": "Not signed in"},
    403: {"description": "Not an admin"},
}


@router.get(
    "/worker-complaints",
    response_model=ApiResponse[PageResponse[WorkerComplaintResponse]],
    summary="Complaints about workers inside the admin's jurisdiction, newest first",
    responses=ADMIN_ONLY,
)
async def list_complaints(
    status: Optional[ComplaintStatus] = Query(None),
    worker_id: Optional[uuid.UUID] = Query(None),
    page: PageParams = Depends(get_page_params),
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[PageResponse[WorkerComplaintResponse]]:
    complaints = await worker_complaint_service.list_in_scope(
        session, admin, page, status=status, worker_id=worker_id
    )
    return ApiResponse(data=complaints)


@router.patch(
    "/worker-complaints/{complaint_id}",
    response_model=ApiResponse[WorkerComplaintResponse],
    summary="Start investigating a complaint, or resolve or dismiss it",
    responses={
        **ADMIN_ONLY,
        404: {"description": "No such complaint about a worker in the admin's jurisdiction"},
        409: {"description": "The complaint is already decided"},
    },
)
async def review_complaint(
    complaint_id: uuid.UUID,
    body: WorkerComplaintReviewRequest,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[WorkerComplaintResponse]:
    complaint = await worker_complaint_service.review_complaint(session, complaint_id, admin, body)
    return ApiResponse(data=complaint)


@router.get(
    "/workers/{worker_id}/complaint-summary",
    response_model=ApiResponse[WorkerComplaintSummaryResponse],
    summary="How many complaints a worker has, by status",
    responses={**ADMIN_ONLY, 404: {"description": "No such worker in the admin's jurisdiction"}},
)
async def get_worker_complaint_summary(
    worker_id: uuid.UUID,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[WorkerComplaintSummaryResponse]:
    summary = await worker_complaint_service.get_worker_summary(session, worker_id, admin)
    return ApiResponse(data=summary)

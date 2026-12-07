"""
Worker Complaint Routes (legacy paths)
======================================
Adapters over ``app/services/worker_complaint_service.py``, which ``/api/v1/worker-complaints``
and ``/api/v1/admin/worker-complaints`` also serve. They keep the old response shapes. A
complaint must now name an issue the caller reported, and its worker must be that issue's.
"""

import uuid
from typing import List, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import ADMIN_ROLES, ComplaintReason, ComplaintStatus
from app.core.database import get_async_session
from app.core.deps import get_current_user_async, require_role_async
from app.core.exceptions import ValidationError
from app.core.pagination import PageParams
from app.models.user_model import User
from app.schemas.worker_complaint_schemas import (
    WorkerComplaintCreateRequest,
    WorkerComplaintResponse,
    WorkerComplaintReviewRequest,
)
from app.services import worker_complaint_service
from app.services.issue_command_service import UploadedPhoto

router = APIRouter(tags=["Worker Complaints"])

require_admin = require_role_async(*ADMIN_ROLES)


class ComplaintCreate(BaseModel):
    worker_id: uuid.UUID = Field(..., description="UUID of the worker being complained about")
    issue_id: Optional[uuid.UUID] = Field(
        None, description="The issue the complaint is about; required, it must be yours"
    )
    reason: str = Field(..., description="rude_behavior | poor_work | delayed | no_show | other")
    description: str = Field(..., min_length=10, max_length=2000)


class ComplaintResolve(BaseModel):
    status: str = Field(..., description="investigating | resolved | dismissed")
    admin_notes: Optional[str] = Field(None, max_length=2000)


REVIEW_STATUSES = (
    ComplaintStatus.INVESTIGATING,
    ComplaintStatus.RESOLVED,
    ComplaintStatus.DISMISSED,
)


def _ensure_one_of(field: str, value: str, allowed: tuple[str, ...]) -> None:
    if value not in allowed:
        raise HTTPException(status_code=400, detail=f"{field} must be one of: {', '.join(allowed)}")


# ── Citizen Endpoints ────────────────────────────────────────────────────────


@router.post(
    "/workers/complaints",
    response_model=WorkerComplaintResponse,
    status_code=201,
    summary="Legacy: use POST /api/v1/worker-complaints",
)
async def file_complaint(
    body: ComplaintCreate,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> WorkerComplaintResponse:
    _ensure_one_of("reason", body.reason, tuple(ComplaintReason))
    if body.issue_id is None:
        raise ValidationError("issue_id", "Name the issue the complaint is about")
    return await worker_complaint_service.create_complaint(
        session,
        current_user,
        WorkerComplaintCreateRequest(
            issue_id=body.issue_id,
            reason=ComplaintReason(body.reason),
            description=body.description,
        ),
        expected_worker_id=body.worker_id,
    )


@router.post(
    "/workers/complaints/{complaint_id}/photos",
    response_model=WorkerComplaintResponse,
    summary="Legacy: use POST /api/v1/worker-complaints/{complaint_id}/photos",
)
async def upload_complaint_photos(
    complaint_id: uuid.UUID,
    photos: List[UploadFile] = File(...),
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> WorkerComplaintResponse:
    uploaded = [
        UploadedPhoto(
            filename=photo.filename or "photo",
            content_type=photo.content_type or "application/octet-stream",
            content=await photo.read(),
        )
        for photo in photos
    ]
    return await worker_complaint_service.add_photos(session, complaint_id, current_user, uploaded)


@router.get(
    "/me/complaints",
    response_model=List[WorkerComplaintResponse],
    summary="Legacy: use GET /api/v1/worker-complaints",
)
async def get_my_complaints(
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> List[WorkerComplaintResponse]:
    filed = await worker_complaint_service.list_filed(
        session, current_user, PageParams(page=page, size=size)
    )
    return filed.items


# ── Admin Endpoints ──────────────────────────────────────────────────────────


@router.get(
    "/admin/complaints",
    response_model=List[WorkerComplaintResponse],
    summary="Legacy: use GET /api/v1/admin/worker-complaints",
)
async def list_complaints(
    status_filter: Optional[str] = Query(None, alias="status"),
    worker_id: Optional[uuid.UUID] = Query(None),
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
    current_user: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> List[WorkerComplaintResponse]:
    # An unknown status reached the database enum and answered 500.
    if status_filter is not None and status_filter not in set(ComplaintStatus):
        raise ValidationError("status", f"must be one of: {', '.join(ComplaintStatus)}")
    complaints = await worker_complaint_service.list_in_scope(
        session,
        current_user,
        PageParams(page=page, size=size),
        status=ComplaintStatus(status_filter) if status_filter else None,
        worker_id=worker_id,
    )
    return complaints.items


@router.post(
    "/admin/complaints/{complaint_id}/resolve",
    response_model=WorkerComplaintResponse,
    summary="Legacy: use PATCH /api/v1/admin/worker-complaints/{complaint_id}",
)
async def resolve_complaint(
    complaint_id: uuid.UUID,
    body: ComplaintResolve,
    current_user: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> WorkerComplaintResponse:
    _ensure_one_of("status", body.status, REVIEW_STATUSES)
    return await worker_complaint_service.review_complaint(
        session,
        complaint_id,
        current_user,
        WorkerComplaintReviewRequest.model_validate(
            {"status": body.status, "admin_notes": body.admin_notes}
        ),
    )


@router.get(
    "/admin/workers/{worker_id}/complaints",
    response_model=dict,
    summary="Legacy: use GET /api/v1/admin/workers/{worker_id}/complaint-summary",
)
async def worker_complaint_summary(
    worker_id: uuid.UUID,
    current_user: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    summary = await worker_complaint_service.get_worker_summary(session, worker_id, current_user)
    return {
        "worker_id": str(summary.worker_id),
        "total_complaints": summary.total_complaints,
        "pending": summary.pending,
        "resolved": summary.resolved,
        "dismissed": summary.dismissed,
    }

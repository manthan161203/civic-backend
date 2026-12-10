"""``/api/v1/worker-complaints``: a reporter's complaints about the worker on their issue."""

import uuid
from typing import Any

from fastapi import APIRouter, Depends, File, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_async_session
from app.core.deps import get_current_user_async
from app.core.pagination import PageParams, get_page_params
from app.models.user_model import User
from app.schemas.api_response_schemas import ApiResponse, PageResponse
from app.schemas.worker_complaint_schemas import (
    WorkerComplaintCreateRequest,
    WorkerComplaintResponse,
)
from app.services import worker_complaint_service
from app.services.issue_command_service import UploadedPhoto

router = APIRouter(prefix="/worker-complaints", tags=["Worker complaints"])

SIGNED_IN: dict[int | str, dict[str, Any]] = {401: {"description": "Not signed in"}}


@router.post(
    "",
    response_model=ApiResponse[WorkerComplaintResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Complain about the worker on an issue you reported",
    responses={
        **SIGNED_IN,
        400: {"description": "No worker has been assigned to the issue"},
        403: {"description": "Not the issue's reporter"},
        404: {"description": "No such live issue"},
        409: {"description": "You already have an open complaint about this issue's worker"},
        422: {"description": "Unknown reason, or the description is too short or too long"},
    },
)
async def create_complaint(
    body: WorkerComplaintCreateRequest,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[WorkerComplaintResponse]:
    complaint = await worker_complaint_service.create_complaint(session, current_user, body)
    return ApiResponse(data=complaint, message="Complaint filed. The area's admins will review it.")


@router.get(
    "",
    response_model=ApiResponse[PageResponse[WorkerComplaintResponse]],
    summary="The complaints you filed, newest first",
    responses=SIGNED_IN,
)
async def list_my_complaints(
    page: PageParams = Depends(get_page_params),
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[PageResponse[WorkerComplaintResponse]]:
    return ApiResponse(data=await worker_complaint_service.list_filed(session, current_user, page))


@router.post(
    "/{complaint_id}/photos",
    response_model=ApiResponse[WorkerComplaintResponse],
    summary="Add evidence photos to your open complaint",
    responses={
        **SIGNED_IN,
        404: {"description": "No such complaint filed by you"},
        409: {"description": "The complaint was decided, or the photo limit was reached"},
        422: {"description": "No photos, too many, or not an image"},
        503: {"description": "Photo storage is unavailable"},
    },
)
async def add_complaint_photos(
    complaint_id: uuid.UUID,
    photos: list[UploadFile] = File(...),
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[WorkerComplaintResponse]:
    uploaded = [
        UploadedPhoto(
            filename=photo.filename or "photo",
            content_type=photo.content_type or "application/octet-stream",
            content=await photo.read(),
        )
        for photo in photos
    ]
    complaint = await worker_complaint_service.add_photos(
        session, complaint_id, current_user, uploaded
    )
    return ApiResponse(data=complaint)

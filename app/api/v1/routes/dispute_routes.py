"""``/api/v1/issues/{issue_id}/disputes``: the reporter disputing a resolution."""

import uuid
from typing import Any

from fastapi import APIRouter, Depends, File, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_async_session
from app.core.deps import get_current_user_async
from app.models.user_model import User
from app.schemas.api_response_schemas import ApiResponse
from app.schemas.dispute_schemas import DisputeCreateRequest, DisputeResponse
from app.services import dispute_service
from app.services.issue_command_service import UploadedPhoto

router = APIRouter(prefix="/issues", tags=["Disputes"])

NOT_FOUND: dict[int | str, dict[str, Any]] = {
    401: {"description": "Not signed in"},
    404: {"description": "The issue (or the caller's active dispute on it) does not exist"},
}


@router.post(
    "/{issue_id}/disputes",
    response_model=ApiResponse[DisputeResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Dispute a resolved issue you reported; it goes back to open",
    responses={
        **NOT_FOUND,
        400: {"description": "The issue is not resolved"},
        403: {"description": "Not the issue's reporter"},
        409: {"description": "The issue already has an open dispute"},
        422: {"description": "The reason is too short or too long"},
    },
)
async def create_dispute(
    issue_id: uuid.UUID,
    body: DisputeCreateRequest,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[DisputeResponse]:
    dispute = await dispute_service.create_dispute(session, issue_id, current_user, body)
    return ApiResponse(data=dispute, message="Dispute filed. The issue is reopened for review.")


@router.post(
    "/{issue_id}/disputes/photos",
    response_model=ApiResponse[DisputeResponse],
    summary="Add evidence photos to your open dispute on the issue",
    responses={
        **NOT_FOUND,
        409: {"description": "The dispute was decided, or the photo limit was reached"},
        422: {"description": "No photos, too many, or not an image"},
    },
)
async def add_dispute_photos(
    issue_id: uuid.UUID,
    photos: list[UploadFile] = File(...),
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[DisputeResponse]:
    uploaded = [
        UploadedPhoto(
            filename=photo.filename or "photo",
            content_type=photo.content_type or "application/octet-stream",
            content=await photo.read(),
        )
        for photo in photos
    ]
    dispute = await dispute_service.add_photos(session, issue_id, current_user, uploaded)
    return ApiResponse(data=dispute)


@router.get(
    "/{issue_id}/disputes",
    response_model=ApiResponse[list[DisputeResponse]],
    summary="The issue's disputes: its reporter, its worker, or an admin in scope",
    responses={**NOT_FOUND, 403: {"description": "A worker not assigned to the issue"}},
)
async def list_issue_disputes(
    issue_id: uuid.UUID,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[list[DisputeResponse]]:
    return ApiResponse(data=await dispute_service.list_for_issue(session, issue_id, current_user))

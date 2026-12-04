"""
Citizen Features Routes (legacy)
================================
Disputes, satisfaction surveys, bookmarks and custom issue types on the unversioned paths.
They are adapters over the same services as ``/api/v1``, keeping the old shapes until the
P6 cutover: ``dispute_service``, ``survey_service``, ``bookmark_service`` and
``custom_issue_type_service``.
"""

import uuid
from datetime import datetime
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.constants.enums import ADMIN_ROLES, DisputeStatus
from app.core.database import get_async_session
from app.core.deps import get_current_user, get_current_user_async, require_role_async
from app.core.exceptions import ConflictError, ResourceNotFoundError
from app.core.logger import get_logger
from app.core.pagination import PageParams
from app.database import get_db
from app.models.issue_bookmark_model import IssueBookmark
from app.models.user_model import User
from app.schemas.custom_issue_type_schemas import CustomIssueTypeResponse
from app.schemas.dispute_schemas import DisputeCreateRequest, DisputeResponse, DisputeReviewRequest
from app.schemas.survey_schemas import SurveyCreateRequest, SurveyResponse
from app.services import (
    bookmark_service,
    custom_issue_type_service,
    dispute_service,
    survey_service,
)
from app.services.issue_command_service import UploadedPhoto

logger = get_logger("citizen_features")

router = APIRouter(tags=["Citizen Features"])

# The legacy stats listed every survey; the adapter keeps the shape but stops here.
LEGACY_SURVEY_LIST_LIMIT = 500
LEGACY_RECENT_FEEDBACK_COUNT = 20
require_admin_async = require_role_async(*ADMIN_ROLES)


class DisputeResolve(BaseModel):
    outcome: Literal["accepted", "rejected"]
    admin_notes: Optional[str] = Field(None, max_length=2000)


class BookmarkResponse(BaseModel):
    id: uuid.UUID
    issue_id: uuid.UUID
    created_at: datetime

    model_config = {"from_attributes": True}


# ── Disputes ──────────────────────────────────────────────────────────────────


@router.post(
    "/issues/{issue_id}/dispute",
    response_model=DisputeResponse,
    status_code=201,
    summary="Legacy: use POST /api/v1/issues/{issue_id}/disputes",
)
async def create_dispute(
    issue_id: uuid.UUID,
    body: DisputeCreateRequest,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> DisputeResponse:
    return await dispute_service.create_dispute(session, issue_id, current_user, body)


@router.post(
    "/issues/{issue_id}/dispute/photos",
    response_model=DisputeResponse,
    summary="Legacy: use POST /api/v1/issues/{issue_id}/disputes/photos",
)
async def upload_dispute_photos(
    issue_id: uuid.UUID,
    photos: List[UploadFile] = File(...),
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> DisputeResponse:
    uploaded = [
        UploadedPhoto(
            filename=photo.filename or "photo",
            content_type=photo.content_type or "application/octet-stream",
            content=await photo.read(),
        )
        for photo in photos
    ]
    return await dispute_service.add_photos(session, issue_id, current_user, uploaded)


@router.get(
    "/issues/{issue_id}/disputes",
    response_model=List[DisputeResponse],
    summary="Legacy: use GET /api/v1/issues/{issue_id}/disputes",
)
async def get_issue_disputes(
    issue_id: uuid.UUID,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> List[DisputeResponse]:
    return await dispute_service.list_for_issue(session, issue_id, current_user)


@router.post(
    "/admin/disputes/{dispute_id}/resolve",
    response_model=DisputeResponse,
    summary="Legacy: use PATCH /api/v1/admin/disputes/{dispute_id}",
)
async def resolve_dispute(
    dispute_id: uuid.UUID,
    body: DisputeResolve,
    admin: User = Depends(require_admin_async),
    session: AsyncSession = Depends(get_async_session),
) -> DisputeResponse:
    return await dispute_service.review_dispute(
        session,
        dispute_id,
        admin,
        DisputeReviewRequest.model_validate(
            {"status": body.outcome, "admin_notes": body.admin_notes}
        ),
    )


@router.get(
    "/admin/disputes", response_model=dict, summary="Legacy: use GET /api/v1/admin/disputes"
)
async def list_disputes(
    status_filter: Optional[DisputeStatus] = Query(None, alias="status"),
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
    admin: User = Depends(require_admin_async),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    found = await dispute_service.list_in_scope(
        session, admin, PageParams(page=page, size=size), status=status_filter
    )
    return {
        "items": found.items,
        "total": found.total,
        "page": page,
        "size": size,
        "pages": (found.total + size - 1) // size,
    }


# ── Satisfaction surveys ──────────────────────────────────────────────────────


@router.post(
    "/issues/{issue_id}/survey",
    response_model=SurveyResponse,
    status_code=201,
    summary="Legacy: use POST /api/v1/issues/{issue_id}/survey",
)
async def submit_survey(
    issue_id: uuid.UUID,
    body: SurveyCreateRequest,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> SurveyResponse:
    return await survey_service.submit_survey(session, issue_id, current_user, body)


@router.get(
    "/issues/{issue_id}/survey",
    response_model=SurveyResponse,
    summary="Legacy: use GET /api/v1/issues/{issue_id}/survey",
)
async def get_survey(
    issue_id: uuid.UUID,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> SurveyResponse:
    return await survey_service.get_survey(session, issue_id, current_user)


@router.get(
    "/me/surveys", response_model=List[SurveyResponse], summary="Legacy: use GET /api/v1/me/surveys"
)
async def get_my_surveys(
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> List[SurveyResponse]:
    found = await survey_service.list_mine(session, current_user, PageParams(page=page, size=size))
    return found.items


@router.get(
    "/admin/surveys/stats",
    response_model=dict,
    summary="Legacy: use GET /api/v1/admin/surveys/stats and /api/v1/admin/surveys",
)
async def survey_stats(
    days: int = Query(30, ge=1, le=365),
    admin: User = Depends(require_admin_async),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    """The old shape, without the citizen's id on each survey, and the list capped."""
    stats = await survey_service.calculate_stats(session, admin, days)
    recent = await survey_service.list_in_scope(
        session, admin, days, PageParams(page=1, size=LEGACY_SURVEY_LIST_LIMIT)
    )
    surveys = [survey.model_dump(mode="json") for survey in recent.items]
    return {
        **stats.model_dump(exclude={"period_days"}),
        "recent_feedback": surveys[:LEGACY_RECENT_FEEDBACK_COUNT],
        "all_surveys": surveys,
    }


# ── Bookmarks (#8) ───────────────────────────────────────────────────────────


@router.post(
    "/issues/{issue_id}/bookmark",
    response_model=BookmarkResponse,
    status_code=201,
    summary="Legacy: use PUT /api/v1/issues/{issue_id}/bookmark",
    responses={404: {"description": "Issue not found"}, 409: {"description": "Already bookmarked"}},
)
async def bookmark_issue(
    issue_id: uuid.UUID,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> BookmarkResponse:
    change = await bookmark_service.add_bookmark(session, issue_id, current_user)
    if not change.is_created:
        raise ConflictError("Issue already bookmarked")
    return BookmarkResponse.model_validate(change.bookmark)


@router.delete(
    "/issues/{issue_id}/bookmark",
    response_model=dict,
    summary="Legacy: use DELETE /api/v1/issues/{issue_id}/bookmark",
    responses={404: {"description": "Bookmark not found"}},
)
async def remove_bookmark(
    issue_id: uuid.UUID,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    if not await bookmark_service.remove_bookmark(session, issue_id, current_user):
        raise ResourceNotFoundError("Bookmark", issue_id)
    return {"deleted": True}


@router.get("/me/bookmarks", response_model=List[BookmarkResponse])
def get_bookmarks(
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Get all bookmarked issues for the current user."""
    items = (
        db.query(IssueBookmark)
        .filter(IssueBookmark.user_id == current_user.id)
        .order_by(IssueBookmark.created_at.desc())
        .offset((page - 1) * size)
        .limit(size)
        .all()
    )
    return [BookmarkResponse.model_validate(b) for b in items]


# ── Custom issue types ────────────────────────────────────────────────────────


@router.get(
    "/admin/custom-issue-types",
    response_model=List[CustomIssueTypeResponse],
    summary="Legacy: use GET /api/v1/admin/custom-issue-types",
)
async def list_custom_issue_types(
    # Named status_filter: a parameter called `status` would shadow names used here.
    status_filter: Optional[str] = Query(None, alias="status"),
    approved_only: bool = Query(False),
    admin: User = Depends(require_admin_async),
    session: AsyncSession = Depends(get_async_session),
) -> List[CustomIssueTypeResponse]:
    """``status`` is approved or pending. Rejection is not tracked, so it is refused rather
    than answered with the pending list."""
    is_approved: Optional[bool] = True if approved_only else None
    if status_filter == "approved":
        is_approved = True
    elif status_filter == "pending":
        is_approved = False
    elif status_filter == "rejected":
        raise HTTPException(
            status_code=400,
            detail="Rejection is not tracked separately from pending. Use status=pending.",
        )
    elif status_filter:
        raise HTTPException(status_code=400, detail="status must be one of: approved, pending")
    return await custom_issue_type_service.list_types(session, is_approved=is_approved)


@router.post(
    "/admin/custom-issue-types/{type_id}/approve",
    response_model=CustomIssueTypeResponse,
    summary="Legacy: use POST /api/v1/admin/custom-issue-types/{type_id}/approve",
)
async def approve_custom_issue_type(
    type_id: uuid.UUID,
    admin: User = Depends(require_admin_async),
    session: AsyncSession = Depends(get_async_session),
) -> CustomIssueTypeResponse:
    return await custom_issue_type_service.approve_type(session, type_id, admin)


@router.get(
    "/issues/custom-types",
    response_model=List[CustomIssueTypeResponse],
    summary="Legacy: use GET /api/v1/custom-issue-types",
)
async def get_approved_custom_types(
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> List[CustomIssueTypeResponse]:
    return await custom_issue_type_service.list_types(session, is_approved=True)

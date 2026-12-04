"""
Issue Routes
============
Endpoints for creating, viewing, updating, and commenting on civic issues.

Frontend Integration Notes:
- Issue creation is a two-step process: ``POST /issues`` then ``POST /issues/{id}/photos``.
- AI classification happens automatically on the first before-photo upload.
- Citizens see only their own issues; workers see only their assigned tasks; admins see all.
- Status flow: open → assigned → in_progress → resolved → closed.
"""

import uuid
from typing import List, Optional

from fastapi import APIRouter, Depends, File, Query, Request, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession


from app.core.config import settings
from app.constants.enums import (
    ADMIN_ROLES as ADMIN_ROLE_ENUMS,
    IssuePriority,
    IssueStatus,
    Language,
    UserRole,
)
from app.api.v1.routes.ai_routes import (
    TRANSCRIPTION_ERRORS,
    TRANSCRIPTION_RATE_LIMIT_SCOPE,
    transcription_limit,
)
from app.core.database import get_async_session
from app.core.deps import (
    get_current_user_async,
    require_role_async,
)
from app.core.pagination import PageParams
from app.core.rate_limit import limiter
from app.core.logger import get_logger
from app.models.user_model import User
from app.schemas.issue_schemas import (
    IssueCommentCreate,
    IssueCommentResponse,
    IssueCreate,
    IssueListResponse,
    IssueResponse,
    IssueUpdate,
)
from app.services.utils import (
    validate_issue_status_filter,
)
from app.schemas.api_response_schemas import PageResponse
from app.services import (
    comment_service,
    issue_command_service,
    issue_query_service,
    transcription_service,
)
from app.services.issue_command_service import UploadedPhoto
from app.services.issue_query_service import IssueFilters
from app.services.ward_health_service import DEFAULT_WINDOW_DAYS

logger = get_logger("issues")

# Citizens this close to an SOS report are alerted.

router = APIRouter(prefix="/issues", tags=["Issues"])

require_any_admin_async = require_role_async(*ADMIN_ROLE_ENUMS)
require_reporter_async = require_role_async(UserRole.CITIZEN, UserRole.ADMIN)


def _legacy_filters(
    status_filter: Optional[str],
    priority: Optional[str],
    issue_type: Optional[str],
    ward: Optional[str],
) -> IssueFilters:
    """Old query parameters as filters: an unknown status is a 422, an unknown priority is ignored."""
    validate_issue_status_filter(status_filter)
    return IssueFilters(
        status=IssueStatus(status_filter) if status_filter else None,
        priority=IssuePriority(priority)
        if priority in IssuePriority.__members__.values()
        else None,
        issue_type=issue_type,
        ward=ward,
    )


def _as_issue_list(page: PageResponse[IssueResponse]) -> IssueListResponse:
    return IssueListResponse(items=page.items, total=page.total, page=page.page, size=page.size)


@router.post(
    "",
    response_model=IssueResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Legacy: use POST /api/v1/issues",
)
async def create_issue(
    body: IssueCreate,
    reporter: User = Depends(require_reporter_async),
    session: AsyncSession = Depends(get_async_session),
) -> IssueResponse:
    return await issue_command_service.report_issue(session, reporter, body)


@router.post(
    "/{issue_id}/photos",
    response_model=IssueResponse,
    summary="Legacy: use POST /api/v1/issues/{issue_id}/photos",
)
async def upload_photos(
    issue_id: uuid.UUID,
    photos: List[UploadFile] = File(...),
    photo_type: str = Query("before", pattern="^(before|after)$"),
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> IssueResponse:
    uploaded = [
        UploadedPhoto(
            filename=photo.filename or "photo",
            content_type=photo.content_type or "application/octet-stream",
            content=await photo.read(),
        )
        for photo in photos
    ]
    return await issue_command_service.add_photos(
        session, current_user, issue_id, photo_type, uploaded
    )


@router.delete(
    "/{issue_id}/photos",
    response_model=IssueResponse,
    summary="Legacy: use DELETE /api/v1/issues/{issue_id}/photos",
)
async def delete_photo(
    issue_id: uuid.UUID,
    url: str = Query(..., description="Exact URL of the photo to remove"),
    photo_type: str = Query("before", pattern="^(before|after)$"),
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> IssueResponse:
    return await issue_command_service.remove_photo(
        session, current_user, issue_id, photo_type, url
    )


@router.get(
    "/nearby",
    response_model=List[IssueResponse],
    summary="Legacy: use GET /api/v1/issues/nearby",
)
async def get_nearby_issues(
    lat: float = Query(..., description="Latitude of the center point"),
    lng: float = Query(..., description="Longitude of the center point"),
    radius_km: float = Query(2.0, gt=0, le=20.0, description="Search radius in km (max 20)"),
    issue_type: Optional[str] = Query(None, description="Filter by issue type"),
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> List[IssueResponse]:
    return await issue_query_service.list_nearby_issues(
        session, current_user, lat, lng, radius_km, issue_type
    )


@router.get("", response_model=IssueListResponse, summary="Legacy: use GET /api/v1/issues")
async def list_issues(
    page: int = Query(1, ge=1, description="Page number (1-indexed)"),
    size: int = Query(20, ge=1, le=100, description="Items per page (max 100)"),
    status_filter: Optional[str] = Query(None, alias="status", description="Filter by status"),
    issue_type: Optional[str] = Query(None, description="Filter by issue type"),
    ward: Optional[str] = Query(None, description="Filter by ward"),
    priority: Optional[str] = Query(
        None, description="Filter by priority (urgent, high, medium, low)"
    ),
    sort: Optional[str] = Query(
        None, description="Sort order: newest (default), oldest, most_upvoted"
    ),
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> IssueListResponse:
    filters = _legacy_filters(status_filter, priority, issue_type, ward)
    issues = await issue_query_service.list_issues(
        session, current_user, filters, PageParams(page=page, size=size), sort
    )
    return _as_issue_list(issues)


@router.get(
    "/following",
    response_model=IssueListResponse,
    summary="Legacy: use GET /api/v1/issues/following",
)
async def list_following_issues(
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> IssueListResponse:
    issues = await issue_query_service.list_following_issues(
        session, current_user, PageParams(page=page, size=size)
    )
    return _as_issue_list(issues)


@router.get(
    "/ward-health", response_model=dict, summary="Legacy: use GET /api/v1/issues/ward-health"
)
async def ward_health_score(
    ward: str = Query(..., description="Ward name/number to calculate health score for"),
    _current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    health = await issue_query_service.get_ward_health(session, ward, days=DEFAULT_WINDOW_DAYS)
    return health.model_dump(mode="json")


@router.post(
    "/{issue_id}/reopen",
    response_model=IssueResponse,
    summary="Legacy: use POST /api/v1/issues/{issue_id}/reopen",
)
async def reopen_issue(
    issue_id: uuid.UUID,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> IssueResponse:
    return await issue_command_service.reopen_issue(session, current_user, issue_id)


@router.get(
    "/{issue_id}/timeline",
    response_model=list[dict],
    summary="Legacy: use GET /api/v1/issues/{issue_id}/timeline",
)
async def get_issue_timeline(
    issue_id: uuid.UUID,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> list[dict]:
    events = await issue_query_service.get_issue_timeline(session, issue_id, current_user)
    return [event.model_dump(mode="json") for event in events]


@router.get(
    "/{issue_id}", response_model=IssueResponse, summary="Legacy: use GET /api/v1/issues/{issue_id}"
)
async def get_issue(
    issue_id: uuid.UUID,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> IssueResponse:
    return await issue_query_service.get_issue(session, issue_id, current_user)


@router.patch(
    "/{issue_id}",
    response_model=IssueResponse,
    summary="Legacy: use PATCH /api/v1/issues/{issue_id}",
)
async def update_issue(
    issue_id: uuid.UUID,
    body: IssueUpdate,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> IssueResponse:
    return await issue_command_service.update_issue(session, current_user, issue_id, body)


@router.post(
    "/{issue_id}/comments",
    response_model=IssueCommentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Legacy: use POST /api/v1/issues/{issue_id}/comments",
)
async def add_comment(
    issue_id: uuid.UUID,
    body: IssueCommentCreate,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> IssueCommentResponse:
    return await comment_service.add_comment(session, issue_id, current_user, body)


@router.get(
    "/{issue_id}/comments",
    response_model=List[IssueCommentResponse],
    summary="Legacy: use GET /api/v1/issues/{issue_id}/comments",
)
async def list_comments(
    issue_id: uuid.UUID,
    limit: int = Query(comment_service.MAX_COMMENTS_RETURNED, ge=1, le=500),
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> List[IssueCommentResponse]:
    return await comment_service.list_comments(session, issue_id, current_user, limit=limit)


@router.delete(
    "/{issue_id}/comments/{comment_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Legacy: use DELETE /api/v1/issues/{issue_id}/comments/{comment_id}",
)
async def delete_comment(
    issue_id: uuid.UUID,
    comment_id: uuid.UUID,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> None:
    await comment_service.delete_comment(session, issue_id, comment_id, current_user)


# NOTE: Upvote POST/DELETE endpoints are defined in features.py with
# rewards integration and auto-escalation logic.


# ───────────────────────────────────────────────────────────────────────────────
# SLA & Auto-Escalation Endpoints (Admin Only)
# ───────────────────────────────────────────────────────────────────────────────


@router.get(
    "/sla/dashboard", response_model=dict, summary="Legacy: use GET /api/v1/issues/sla/dashboard"
)
async def sla_dashboard(
    admin: User = Depends(require_any_admin_async),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    dashboard = await issue_query_service.get_sla_dashboard(session, admin)
    return dashboard.model_dump(mode="json")


@router.get(
    "/sla/{issue_id}", response_model=dict, summary="Legacy: use GET /api/v1/issues/sla/{issue_id}"
)
async def issue_sla_status(
    issue_id: uuid.UUID,
    admin: User = Depends(require_any_admin_async),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    sla = await issue_query_service.get_issue_sla(session, issue_id, admin)
    return sla.model_dump(mode="json")


# ── Voice transcription ──────────────────────────────────────────────────────


@router.post(
    "/transcribe",
    response_model=dict,
    summary="Legacy: use POST /api/v1/ai/transcriptions",
    responses=TRANSCRIPTION_ERRORS,
)
@limiter.shared_limit(transcription_limit, scope=TRANSCRIPTION_RATE_LIMIT_SCOPE)
async def transcribe_audio(
    request: Request,
    audio: UploadFile = File(..., description="WAV, MP3, M4A, AAC, OGG, FLAC or WebM audio"),
    language: Language = Query(Language.HINDI, description="The language spoken: en, hi or gu"),
    current_user: User = Depends(get_current_user_async),
) -> dict:
    text = await transcription_service.transcribe_audio(
        await audio.read(), language, user_id=current_user.id
    )
    return {"text": text, "language": language, "model": settings.GEMINI_TRANSCRIBE_MODEL}

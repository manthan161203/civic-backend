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

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile, status
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session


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
    ADMIN_ROLES,
    apply_admin_scope,
    get_current_user,
    get_current_user_async,
    require_role_async,
)
from app.core.pagination import PageParams
from app.core.rate_limit import limiter
from app.core.logger import get_logger
from app.database import get_db
from app.models.issue_model import Issue
from app.models.issue_comment import IssueComment
from app.models.user_model import User
from app.schemas.issue_schemas import (
    IssueCommentCreate,
    IssueCommentResponse,
    IssueCreate,
    IssueListResponse,
    IssueResponse,
    IssueUpdate,
)
from app.services.notification_service import notify_localized
from app.services.utils import (
    validate_issue_status_filter,
)
from app.schemas.api_response_schemas import PageResponse
from app.services import issue_command_service, issue_query_service, transcription_service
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


# ───────────────────────────────────────────────────────────────────────────────
# Helper Functions
# ───────────────────────────────────────────────────────────────────────────────


def _get_comment_count(db: Session, issue_id: uuid.UUID) -> int:
    """Get the number of comments for a single issue."""
    count = db.query(func.count(IssueComment.id)).filter(IssueComment.issue_id == issue_id).scalar()
    return count or 0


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


def _check_comment_access(issue: Issue, current_user: User, db: Session) -> None:
    """Enforce who may read and write comments on an issue.

    - Citizens: only issues they reported.
    - Workers: only issues assigned to them.
    - Admins: only issues inside their geographic scope (super-admins: all).

    This was an empty ``pass`` while the docstrings of both callers stated these
    exact rules and documented a 403 that could never fire. The restriction is
    not novel — ``list_issues`` already limits a citizen to
    ``Issue.reporter_id == current_user.id``, so a citizen could not see another
    citizen's issue in a listing but could read and post on its comment thread
    by issue ID.

    Raises:
        HTTPException 403: The user has no access to this issue.
    """
    if current_user.role == "citizen":
        allowed = issue.reporter_id == current_user.id
    elif current_user.role == "worker":
        allowed = issue.assigned_worker_id == current_user.id
    elif current_user.role in ADMIN_ROLES:
        allowed = bool(
            apply_admin_scope(
                db.query(Issue.id).filter(Issue.id == issue.id), current_user, Issue
            ).first()
        )
    else:
        allowed = False

    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have access to this issue",
        )


@router.post(
    "/{issue_id}/comments", response_model=IssueCommentResponse, status_code=status.HTTP_201_CREATED
)
def add_comment(
    issue_id: uuid.UUID,
    body: IssueCommentCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Post a comment/update on an issue.

    Access control:
    - **Citizens**: own issues only.
    - **Workers**: assigned issues only.
    - **Admins**: any issue.

    Returns:
        ``IssueCommentResponse`` with comment details and author info.

    Raises:
        403: User doesn't have access to this issue.
        404: Issue not found.
        400: Comment nesting exceeds maximum depth (prevents DoS via deep replies).
    """
    issue = db.query(Issue).filter(Issue.id == issue_id).first()
    if not issue:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Issue not found")

    _check_comment_access(issue, current_user, db)

    # MEDIUM PRIORITY BUG FIX #3: Comment nesting DoS protection
    MAX_COMMENT_DEPTH = 5

    # Validate parent_id if provided
    if body.parent_id:
        parent = (
            db.query(IssueComment)
            .filter(
                IssueComment.id == body.parent_id,
                IssueComment.issue_id == issue_id,
            )
            .first()
        )
        if not parent:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Parent comment not found"
            )

        # Check nesting depth to prevent DoS
        depth = 1
        current_parent = parent
        while current_parent.parent_id:
            depth += 1
            current_parent = (
                db.query(IssueComment).filter(IssueComment.id == current_parent.parent_id).first()
            )
            if not current_parent:
                break
            if depth >= MAX_COMMENT_DEPTH:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Comment nesting exceeds maximum depth of {MAX_COMMENT_DEPTH} levels",
                )

    # Only workers and admins may post internal notes; silently downgrade for citizens
    is_internal = body.is_internal and current_user.role in (
        "worker",
        "admin",
        "district_admin",
        "taluka_admin",
        "ward_admin",
    )

    try:
        comment = IssueComment(
            issue_id=issue_id,
            author_id=current_user.id,
            body=body.body.strip(),
            parent_id=body.parent_id,
            is_internal=is_internal,
        )
        db.add(comment)
        db.commit()
        db.refresh(comment)
    except Exception as e:
        logger.error(f"Error adding comment to issue {issue_id}: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to add comment. Please try again.",
        )

    logger.info(f"Comment added to issue {issue_id} by user {current_user.id}")

    # Notify reporter when a worker or admin posts a public comment on their issue
    try:
        if (
            not is_internal
            and current_user.role
            in ("worker", "admin", "district_admin", "taluka_admin", "ward_admin")
            and issue.reporter
            and str(issue.reporter_id) != str(current_user.id)
        ):
            notify_localized(
                db=db,
                user=issue.reporter,
                key="comment",
                notification_type="status_update",
                issue_id=str(issue.id),
                issue_type=issue.issue_type,
                ward=issue.ward or "your area",
            )
        # Notify the parent comment's author when someone replies (skip self-replies)
        if body.parent_id and parent:
            parent_author = db.query(User).filter(User.id == parent.author_id).first()
            if parent_author and str(parent_author.id) != str(current_user.id):
                notify_localized(
                    db=db,
                    user=parent_author,
                    key="reply",
                    notification_type="status_update",
                    issue_id=str(issue.id),
                    issue_type=issue.issue_type,
                    ward=issue.ward or "your area",
                )
    except Exception:
        pass  # notifications are best-effort

    resp = IssueCommentResponse.model_validate(comment)
    resp.replies = []
    return resp


@router.get("/{issue_id}/comments", response_model=List[IssueCommentResponse])
def list_comments(
    issue_id: uuid.UUID,
    limit: int = Query(200, ge=1, le=500, description="Maximum comments to return"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """List comments on an issue in chronological order.

    Access control:
    - **Citizens**: own issues only, and only public comments.
    - **Workers**: assigned issues only.
    - **Admins**: issues within their jurisdiction.

    Bounded by ``limit``. This was an unbounded ``.all()`` that then built the
    full reply tree in memory, so one heavily-discussed issue could return an
    arbitrarily large response.

    Returns:
        List of ``IssueCommentResponse`` objects.

    Raises:
        403: User doesn't have access to this issue.
        404: Issue not found.
    """
    issue = db.query(Issue).filter(Issue.id == issue_id).first()
    if not issue:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Issue not found")

    _check_comment_access(issue, current_user, db)

    # Citizens only see public comments; workers and admins see everything
    can_see_internal = current_user.role in (
        "worker",
        "admin",
        "district_admin",
        "taluka_admin",
        "ward_admin",
    )
    q = db.query(IssueComment).filter(IssueComment.issue_id == issue_id)
    if not can_see_internal:
        # Citizens: hide internal notes AND comments authored by workers
        q = (
            q.join(User, User.id == IssueComment.author_id)
            .filter(IssueComment.is_internal == False)  # noqa: E712
            .filter(User.role.notin_(["worker"]))
        )
    all_comments = q.order_by(IssueComment.created_at).limit(limit).all()

    # Build nested structure: top-level comments with replies
    comment_map = {c.id: IssueCommentResponse.model_validate(c) for c in all_comments}
    for resp in comment_map.values():
        resp.replies = []

    top_level = []
    for c in all_comments:
        resp = comment_map[c.id]
        if c.parent_id and c.parent_id in comment_map:
            comment_map[c.parent_id].replies.append(resp)
        elif c.parent_id is None:
            top_level.append(resp)

    return top_level


@router.delete("/{issue_id}/comments/{comment_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_comment(
    issue_id: uuid.UUID,
    comment_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Delete a comment from an issue.

    Permission rules:
    - A user can always delete their **own** comment.
    - Admins can delete **any** comment on any issue.
    - Citizens and workers cannot delete others' comments.

    Raises:
        403: Not the author and not an admin.
        404: Issue or comment not found.
    """
    issue = db.query(Issue).filter(Issue.id == issue_id).first()
    if not issue:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Issue not found")

    comment = (
        db.query(IssueComment)
        .filter(
            IssueComment.id == comment_id,
            IssueComment.issue_id == issue_id,
        )
        .first()
    )
    if not comment:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Comment not found")

    if current_user.role != "admin" and str(comment.author_id) != str(current_user.id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can only delete your own comments",
        )

    try:
        db.delete(comment)
        db.commit()
    except Exception as e:
        db.rollback()
        logger.error(f"Error deleting comment {comment_id}: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to delete comment.",
        )

    logger.info(f"Comment {comment_id} deleted by user {current_user.id}")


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

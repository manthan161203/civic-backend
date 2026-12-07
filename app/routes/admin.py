"""
Admin Routes
============
Endpoints for the admin dashboard, worker/citizen/sub-admin management,
announcements, bulk operations, analytics, and escalation.

Admin Role Hierarchy (ascending privilege):
    ward_admin < taluka_admin < district_admin < admin (super)

Access control:
- All admin roles can access most endpoints.
- Issue/user queries are automatically scoped to the admin's geographic area.
- Sub-admin creation is limited by hierarchy (e.g. ward_admin cannot create admins).
- Only super-admin can access cross-district data or change roles.

Frontend Integration Notes:
- Dashboard stats are live (no caching).
- CSV export returns a downloadable file with ``Content-Disposition`` header.
- Heatmap data returns lat/lng/weight for map visualization libraries.
"""

import uuid
from datetime import timedelta
from typing import Dict, List, Optional


from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import func

from app.core.time import now_utc
from app.services.geofence_utils import MAX_GEOFENCE_RADIUS_KM
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.constants.enums import ADMIN_ROLES, IssuePriority, IssueSeverity, UserRole
from app.core.database import get_async_session
from app.core.deps import (
    apply_admin_scope,
    require_any_admin,
    require_role_async,
)
from app.core.logger import get_logger
from app.services import (
    admin_account_service,
    admin_announcement_service,
    admin_message_service,
    admin_override_service,
    admin_citizen_service,
    admin_geofence_service,
    admin_insight_service,
    admin_issue_service,
    admin_worker_service,
    leaderboard_service,
)
from app.repositories.admin_worker_repository import WorkerFilters
from app.schemas.admin_announcement_schemas import (
    AnnouncementCreateRequest,
    AnnouncementUpdateRequest,
)
from app.schemas.api_response_schemas import PageResponse
from app.schemas.geofence_schemas import (
    ALERT_BODY_MAX_LENGTH,
    ALERT_TITLE_MAX_LENGTH,
    GeofenceAlertCreateRequest,
    GeofenceCreateRequest,
    GeofenceResponse,
    GeofenceUpdateRequest,
)
from app.schemas.admin_message_schemas import AdminMessageResponse, AdminMessageSendRequest
from app.schemas.admin_override_schemas import OverrideGrantRequest
from app.schemas.admin_account_schemas import (
    SubAdminCreateRequest,
    SubAdminUpdateRequest,
    UserRoleChangeRequest,
)
from app.schemas.admin_worker_schemas import (
    WorkerCreateRequest,
    WorkerInvitationResponse,
    WorkerUpdateRequest,
)
from app.schemas.admin_insight_schemas import AdminDashboardResponse
from app.repositories.admin_issue_repository import AdminIssueFilters
from app.schemas.admin_issue_schemas import AdminScopeResponse, BlockResponseRequest
from app.core.pagination import PageParams
from app.database import get_db
from app.models.issue_model import Issue
from app.models.issue_flag_model import IssueFlag
from app.models.user_model import User
from app.schemas.admin import AssignWorker
from app.schemas.auth_schemas import UserResponse

# Admins get the variants carrying the reporter's phone number. Every other
# router uses the plain IssueResponse, which has no phone field to emit — see
# the docstring on IssueReporterInfo.
from app.schemas.issue_schemas import IssueAdminListResponse, IssueAdminResponse
from app.services.utils import (
    apply_not_deleted_filter,
    apply_active_filter,
    validate_issue_status_filter,
)
from app.services.issue_access_service import get_readable_issue_or_404
from app.core.exceptions import InvalidRequestError, ValidationError

logger = get_logger("admin")

router = APIRouter(prefix="/admin", tags=["Admin"])


# ── Dashboard ─────────────────────────────────────────────────────────────────


@router.get(
    "/dashboard",
    response_model=AdminDashboardResponse,
    summary="Legacy: use GET /api/v1/admin/dashboard",
)
async def get_dashboard(
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> AdminDashboardResponse:
    return await admin_insight_service.get_dashboard(session, current_user)


# ── Issues ────────────────────────────────────────────────────────────────────


@router.get(
    "/issues",
    response_model=IssueAdminListResponse,
    summary="Legacy: use GET /api/v1/admin/issues",
)
async def list_all_issues(
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=200),
    status_filter: Optional[str] = Query(None, alias="status"),
    issue_type: Optional[str] = Query(None),
    ward: Optional[str] = Query(None),
    severity: Optional[str] = Query(None),
    priority: Optional[str] = Query(None, description="Filter by priority: urgent/high/medium/low"),
    department: Optional[str] = Query(None, description="Filter by department"),
    is_escalated: Optional[bool] = Query(None, description="True lists only escalated issues."),
    is_blocked: Optional[bool] = Query(
        None, description="True lists only issues a worker has flagged as blocked."
    ),
    ai_flag: Optional[str] = Query(
        None,
        description="Drill-down for the insights screen: low_confidence | poor_resolution",
    ),
    search: Optional[str] = Query(
        None, max_length=200, description="Case-insensitive match on description, address, ward"
    ),
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> IssueAdminListResponse:
    """``status`` is the five-value enum; escalation and blocking are their own flags, so
    "escalated" or "blocked" as a status is a 422 that names ``is_escalated``/``is_blocked``.
    An unknown severity or priority reached the database enum and answered 500; it is a 422.
    """
    validate_issue_status_filter(status_filter)
    if ai_flag is not None and ai_flag not in ("low_confidence", "poor_resolution"):
        # Not silently ignored: the unfiltered list would show under a "low confidence" tab.
        raise HTTPException(
            status_code=422, detail="ai_flag must be 'low_confidence' or 'poor_resolution'"
        )
    if severity is not None and severity not in set(IssueSeverity):
        raise ValidationError("severity", f"must be one of: {', '.join(IssueSeverity)}")
    if priority is not None and priority not in set(IssuePriority):
        raise ValidationError("priority", f"must be one of: {', '.join(IssuePriority)}")
    issues = await admin_issue_service.list_issues(
        session,
        current_user,
        AdminIssueFilters(
            status=status_filter,
            issue_type=issue_type,
            ward=ward,
            severity=severity,
            priority=priority,
            department=department,
            is_escalated=is_escalated,
            is_blocked=is_blocked,
            ai_flag=ai_flag,
            search=search,
        ),
        PageParams(page=page, size=size),
    )
    return IssueAdminListResponse(items=issues.items, total=issues.total, page=page, size=size)


@router.post(
    "/issues/{issue_id}/reassign",
    response_model=IssueAdminResponse,
    summary="Legacy: use POST /api/v1/admin/issues/{issue_id}/assign",
)
async def reassign_worker(
    issue_id: uuid.UUID,
    body: AssignWorker,
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> IssueAdminResponse:
    return await admin_issue_service.assign_worker(session, current_user, issue_id, body.worker_id)


@router.post(
    "/issues/{issue_id}/unblock",
    response_model=IssueAdminResponse,
    summary="Legacy: use POST /api/v1/admin/issues/{issue_id}/unblock",
)
async def unblock_task(
    issue_id: uuid.UUID,
    admin_notes: str = Query(
        ..., min_length=1, max_length=500, description="Why task is being unblocked"
    ),
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> IssueAdminResponse:
    return await admin_issue_service.unblock_issue(session, current_user, issue_id, admin_notes)


@router.get(
    "/blocked-tasks",
    response_model=IssueAdminListResponse,
    summary="Legacy: use GET /api/v1/admin/issues/blocked",
)
async def list_blocked_tasks(
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    sort: str = Query("blocked_duration", description="Ignored: always blocked longest first"),
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> IssueAdminListResponse:
    issues, total = await admin_issue_service.list_blocked(
        session, current_user, offset=offset, limit=limit
    )
    return IssueAdminListResponse(items=issues, total=total, limit=limit, offset=offset)


@router.post(
    "/issues/{issue_id}/respond-to-block",
    response_model=IssueAdminResponse,
    summary="Legacy: use POST /api/v1/admin/issues/{issue_id}/block-responses",
)
async def respond_to_block(
    issue_id: uuid.UUID,
    message: str = Query(
        ..., min_length=1, max_length=500, description="Message to worker about block"
    ),
    resources_provided: str = Query("", description="Comma-separated list of resources provided"),
    can_proceed: bool = Query(False, description="Whether worker can now proceed"),
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> IssueAdminResponse:
    return await admin_issue_service.respond_to_block(
        session,
        current_user,
        issue_id,
        BlockResponseRequest(
            message=message,
            resources_provided=resources_provided or None,
            can_proceed=can_proceed,
        ),
    )


@router.post(
    "/blocked-tasks/bulk-unblock",
    response_model=dict,
    summary="Legacy: use POST /api/v1/admin/issues/bulk-unblock",
)
async def bulk_unblock_tasks(
    issue_ids: list[str] = Query(..., description="List of issue IDs to unblock"),
    admin_notes: str = Query(
        ..., min_length=1, max_length=500, description="Reason for bulk unblock"
    ),
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    if len(issue_ids) > 500:
        raise HTTPException(status_code=400, detail="Maximum 500 issues per bulk operation")
    valid_ids, errors = [], []
    for raw_id in issue_ids:
        try:
            valid_ids.append(uuid.UUID(raw_id))
        except ValueError:
            errors.append(f"{raw_id}: invalid UUID format")
    result = await admin_issue_service.unblock_many(session, current_user, valid_ids, admin_notes)
    return {
        "unblocked_count": result.unblocked_count,
        "total_requested": len(issue_ids),
        "errors": errors + result.errors,
        "message": f"Successfully unblocked {result.unblocked_count} task(s)",
    }


@router.post(
    "/issues/{issue_id}/assign",
    response_model=IssueAdminResponse,
    summary="Legacy: use POST /api/v1/admin/issues/{issue_id}/assign",
)
async def assign_worker(
    issue_id: uuid.UUID,
    body: AssignWorker,
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> IssueAdminResponse:
    return await admin_issue_service.assign_worker(session, current_user, issue_id, body.worker_id)


@router.post(
    "/issues/{issue_id}/escalate",
    response_model=IssueAdminResponse,
    summary="Legacy: use POST /api/v1/admin/issues/{issue_id}/escalate",
)
async def escalate_issue(
    issue_id: uuid.UUID,
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> IssueAdminResponse:
    return await admin_issue_service.escalate_issue(session, current_user, issue_id)


# ── Bulk operations ───────────────────────────────────────────────────────────


class BulkIssueRequest(BaseModel):
    """Bulk operation request body."""

    issue_ids: List[uuid.UUID] = Field(
        ..., min_length=1, max_length=100, description="List of issue UUIDs"
    )
    action: str = Field(..., description="Action: close | escalate | assign")
    worker_id: Optional[uuid.UUID] = Field(None, description="Required for 'assign' action")
    priority: Optional[str] = Field(
        None, description="For 'set_priority' action: urgent/high/medium/low"
    )


@router.post("/issues/bulk")
def bulk_issue_action(
    body: BulkIssueRequest,
    current_user: User = Depends(require_any_admin),
    db: Session = Depends(get_db),
):
    """Perform bulk actions on multiple issues.

    Actions:
    - ``close``        — set status to ``closed``
    - ``escalate``     — set ``is_escalated=true``
    - ``assign``       — assign all to a specific worker (requires ``worker_id``)
    - ``set_priority`` — update priority (requires ``priority``)

    **Roles**: any admin (scoped to their area).

    Returns:
        ``{"processed": int, "skipped": int}``
    """
    allowed = {"close", "escalate", "assign", "set_priority"}
    if body.action not in allowed:
        raise HTTPException(
            status_code=400, detail=f"Invalid action. Must be one of: {', '.join(allowed)}"
        )

    if body.action == "assign" and not body.worker_id:
        raise HTTPException(status_code=400, detail="worker_id required for 'assign' action")
    if body.action == "set_priority" and not body.priority:
        raise HTTPException(status_code=400, detail="priority required for 'set_priority' action")

    worker = None
    if body.action == "assign":
        worker_q = db.query(User).filter(User.id == body.worker_id, User.role == "worker")
        worker_q = apply_active_filter(worker_q)
        worker = worker_q.first()
        if not worker:
            raise HTTPException(status_code=404, detail="Worker not found or inactive")

    try:
        issues = (
            apply_admin_scope(db.query(Issue), current_user, Issue)
            .filter(Issue.id.in_(body.issue_ids))
            .all()
        )

        processed = 0
        for issue in issues:
            if body.action == "close":
                issue.status = "closed"
                processed += 1
            elif body.action == "escalate" and not issue.is_escalated:
                issue.is_escalated = True
                issue.escalated_at = now_utc()
                processed += 1
            elif body.action == "assign" and worker:
                issue.assigned_worker_id = worker.id
                issue.status = "assigned"
                processed += 1
                # Notify worker of assignment
                try:
                    from app.services.notification_service import notify_localized

                    notify_localized(
                        db=db,
                        user=worker,
                        key="assignment",
                        notification_type="assignment",
                        issue_id=str(issue.id),
                        issue_type=issue.issue_type,
                        ward=issue.ward or "your area",
                    )
                except Exception:
                    pass  # don't break the loop if notification fails
            elif body.action == "set_priority":
                issue.priority = body.priority
                processed += 1

        db.commit()
        skipped = len(body.issue_ids) - processed
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"Bulk action error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Bulk operation failed.")

    logger.info(
        f"Admin {current_user.id} bulk '{body.action}': {processed} processed, {skipped} skipped"
    )
    return {"processed": processed, "skipped": skipped}


@router.post("/issues/auto-assign-open", response_model=dict)
def auto_assign_open_issues(
    limit: int = Query(50, ge=1, le=200, description="Max issues to process in one call"),
    current_user: User = Depends(require_any_admin),
    db: Session = Depends(get_db),
):
    """Trigger geo-routing auto-assignment for all unassigned open issues in the admin's scope.

    Useful after workers come online, or after a batch import of issues.
    Processes up to ``limit`` issues per call (default 50) to avoid timeouts.

    Returns:
        ``{"assigned": int, "skipped": int, "total_open": int}``

    **Roles**: any admin (scoped to their area).
    """
    from app.services.geo_service import auto_assign
    from app.services.notification_service import notify_localized

    try:
        query = (
            apply_admin_scope(db.query(Issue), current_user, Issue)
            .filter(
                Issue.status == "open",
                Issue.assigned_worker_id.is_(None),
            )
            .order_by(Issue.is_escalated.desc(), Issue.created_at.asc())
            .limit(limit)
        )
        query = apply_not_deleted_filter(query)
        open_issues = query.all()
        total_open = apply_admin_scope(db.query(func.count(Issue.id)), current_user, Issue).filter(
            Issue.status == "open", Issue.assigned_worker_id.is_(None)
        )
        total_open = apply_not_deleted_filter(total_open).scalar() or 0

        # Assign everything first, then commit once, then notify.
        #
        # This was one COMMIT per issue plus one notify (another commit, plus a
        # blocking FCM round-trip) inside the loop — up to 400 commits and 200
        # push calls in a single HTTP request at limit=200. Worse, the handler
        # below raised 500 with no rollback, so a failure at issue 137 left 136
        # issues assigned while telling the admin the operation had failed.
        assigned = []
        skipped_count = 0
        for issue in open_issues:
            if auto_assign(issue, db):
                assigned.append(issue)
            else:
                skipped_count += 1

        db.commit()
        assigned_count = len(assigned)

        # Notifications are best-effort and come after the state is durable, so
        # a push failure cannot undo the assignments.
        for issue in assigned:
            try:
                db.refresh(issue)
                if issue.assigned_worker:
                    notify_localized(
                        db=db,
                        user=issue.assigned_worker,
                        key="assignment",
                        notification_type="assignment",
                        issue_id=str(issue.id),
                        issue_type=issue.issue_type,
                        ward=issue.ward or "your area",
                    )
            except Exception as e:
                logger.warning("Assignment notification failed for issue %s: %s", issue.id, e)
    except Exception as e:
        db.rollback()
        logger.error(f"Auto-assign open issues error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Auto-assignment failed.")

    logger.info(
        f"Admin {current_user.id} triggered auto-assign: "
        f"{assigned_count} assigned, {skipped_count} skipped, {total_open} total open"
    )
    return {"assigned": assigned_count, "skipped": skipped_count, "total_open": total_open}


@router.delete(
    "/users/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Legacy: use DELETE /api/v1/admin/users/{user_id}",
)
async def delete_user(
    user_id: uuid.UUID,
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> None:
    await admin_account_service.delete_user(session, current_user, user_id)


@router.delete(
    "/issues/{issue_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Legacy: use DELETE /api/v1/admin/issues/{issue_id}",
)
async def delete_issue(
    issue_id: uuid.UUID,
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> None:
    await admin_issue_service.delete_issue(session, current_user, issue_id)


# ── CSV Export ────────────────────────────────────────────────────────────────


@router.get("/issues/export")
def export_issues(
    status_filter: Optional[str] = Query(None, alias="status"),
    issue_type: Optional[str] = Query(None),
    ward: Optional[str] = Query(None),
    days: int = Query(30, ge=1, le=365),
    current_user: User = Depends(require_any_admin),
    db: Session = Depends(get_db),
):
    """Export issues as a downloadable CSV file (admin-scoped). **Roles**: any admin."""
    import csv
    import io
    from fastapi.responses import StreamingResponse

    # Before the try: its `except Exception` would turn the 422 into a 500.
    validate_issue_status_filter(status_filter)

    try:
        since = now_utc() - timedelta(days=days)
        query = apply_admin_scope(db.query(Issue), current_user, Issue).filter(
            Issue.created_at >= since
        )
        query = apply_not_deleted_filter(query)

        if status_filter:
            query = query.filter(Issue.status == status_filter)
        if issue_type:
            query = query.filter(Issue.issue_type == issue_type)
        if ward:
            query = query.filter(Issue.ward == ward)

        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(
            [
                "id",
                "issue_type",
                "severity",
                "priority",
                "status",
                "department",
                "ward",
                "address",
                "description",
                "upvote_count",
                "is_escalated",
                "is_blocked",
                "created_at",
                "resolved_at",
            ]
        )
        count = 0
        for i in query.order_by(Issue.created_at.desc()).yield_per(500):
            writer.writerow(
                [
                    str(i.id),
                    i.issue_type,
                    i.severity,
                    i.priority,
                    i.status,
                    i.department or "",
                    i.ward or "",
                    i.address or "",
                    (i.description or "").replace("\n", " "),
                    i.upvote_count,
                    i.is_escalated,
                    i.is_blocked,
                    i.created_at.isoformat() if i.created_at else "",
                    i.resolved_at.isoformat() if i.resolved_at else "",
                ]
            )
            count += 1

        output.seek(0)
    except Exception as e:
        logger.error(f"Error exporting issues: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to export issues.")

    logger.info(f"Admin {current_user.id} exported {count} issues")
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=issues_export.csv"},
    )


# ── Admin scope context ───────────────────────────────────────────────────────


@router.get(
    "/me/scope",
    response_model=AdminScopeResponse,
    summary="Legacy: use GET /api/v1/admin/me/scope",
)
async def get_my_scope(
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> AdminScopeResponse:
    return await admin_issue_service.get_scope(session, current_user)


# ── Workers ───────────────────────────────────────────────────────────────────


@router.get("/workers", response_model=Dict, summary="Legacy: use GET /api/v1/admin/workers")
async def list_workers(
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=200),
    is_online: Optional[bool] = Query(None),
    is_active: Optional[bool] = Query(None),
    pending_invite: Optional[bool] = Query(
        None,
        description="True lists workers who have been invited but have not signed in yet.",
    ),
    ward: Optional[str] = Query(None),
    department: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    workers = await admin_worker_service.list_workers(
        session,
        current_user,
        WorkerFilters(
            is_online=is_online,
            is_active=True if is_active is None else is_active,
            pending_invite=pending_invite,
            ward=ward,
            department=department,
            search=search,
        ),
        PageParams(page=page, size=size),
    )
    return {
        "items": [worker.model_dump() for worker in workers.items],
        "total": workers.total,
        "page": page,
        "size": size,
    }


@router.post(
    "/workers",
    response_model=WorkerInvitationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Legacy: use POST /api/v1/admin/workers",
)
async def create_worker(
    body: WorkerCreateRequest,
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> WorkerInvitationResponse:
    return await admin_worker_service.create_worker(session, current_user, body)


@router.post(
    "/workers/{worker_id}/resend-invitation",
    response_model=WorkerInvitationResponse,
    summary="Legacy: use POST /api/v1/admin/workers/{worker_id}/invitation",
)
async def resend_worker_invitation(
    worker_id: uuid.UUID,
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> WorkerInvitationResponse:
    return await admin_worker_service.resend_invitation(session, current_user, worker_id)


@router.put(
    "/workers/{worker_id}",
    response_model=UserResponse,
    summary="Legacy: use PATCH /api/v1/admin/workers/{worker_id}",
)
async def update_worker(
    worker_id: uuid.UUID,
    body: WorkerUpdateRequest,
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> UserResponse:
    return await admin_worker_service.update_worker(session, current_user, worker_id, body)


@router.post(
    "/workers/{worker_id}/deactivate",
    response_model=UserResponse,
    summary="Legacy: use POST /api/v1/admin/workers/{worker_id}/deactivate",
)
async def deactivate_worker(
    worker_id: uuid.UUID,
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> UserResponse:
    return await admin_worker_service.deactivate_worker(session, current_user, worker_id)


@router.post(
    "/workers/{worker_id}/reactivate",
    response_model=UserResponse,
    summary="Legacy: use POST /api/v1/admin/workers/{worker_id}/reactivate",
)
async def reactivate_worker(
    worker_id: uuid.UUID,
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> UserResponse:
    return await admin_worker_service.reactivate_worker(session, current_user, worker_id)


@router.get(
    "/workers/leaderboard",
    response_model=List[Dict],
    summary="Legacy: use GET /api/v1/admin/workers/leaderboard",
)
async def worker_leaderboard(
    limit: int = Query(10, ge=1, le=50),
    days: Optional[int] = Query(None, ge=1, le=365),
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
):
    """Workers in the admin's jurisdiction, ranked by ledger points.

    ``score`` was finished tasks x average rating and is now the worker's ledger points,
    the same number every other board shows (B21). Deleted issues no longer count, and
    ``name`` never falls back to the phone number. **Roles**: any admin.
    """
    entries, _ = await leaderboard_service.list_admin_worker_leaderboard(
        session, current_user, offset=0, limit=limit, days=days
    )
    return [
        {
            "worker_id": str(entry.user_id),
            "name": entry.name,
            "phone": entry.phone,
            "ward": entry.ward,
            "department": entry.department,
            "is_online": entry.is_online,
            "is_available": entry.is_available,
            "tasks_resolved": entry.tasks_completed,
            "tasks_total": entry.tasks_total,
            "tasks_in_progress": entry.tasks_in_progress,
            "resolution_rate": entry.resolution_rate,
            "avg_rating": entry.avg_rating,
            "score": entry.total_points,
        }
        for entry in entries
    ]


@router.get(
    "/workers/locations",
    response_model=List[Dict],
    summary="Legacy: use GET /api/v1/admin/workers/locations",
)
async def get_all_worker_locations(
    online_only: bool = Query(True),
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> list[dict]:
    locations = await admin_worker_service.list_locations(
        session, current_user, online_only=online_only
    )
    return [location.model_dump(mode="json") for location in locations]


@router.get(
    "/workers/{worker_id}",
    response_model=Dict,
    summary="Legacy: use GET /api/v1/admin/workers/{worker_id}",
)
async def get_worker(
    worker_id: uuid.UUID,
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    profile = await admin_worker_service.get_worker_profile(session, current_user, worker_id)
    return profile.model_dump(mode="json")


@router.get(
    "/workers/{worker_id}/location",
    response_model=Dict,
    summary="Legacy: use GET /api/v1/admin/workers/{worker_id}/location",
)
async def get_worker_location(
    worker_id: uuid.UUID,
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    location = await admin_worker_service.get_location(session, current_user, worker_id)
    return location.model_dump(
        mode="json",
        include={"worker_id", "name", "is_online", "latitude", "longitude", "location_updated_at"},
    )


@router.get(
    "/workers/{worker_id}/report",
    response_model=Dict,
    summary="Legacy: use GET /api/v1/admin/workers/{worker_id}/report",
)
async def get_worker_performance_report(
    worker_id: uuid.UUID,
    days: int = Query(30, ge=1, le=365, description="Number of days to look back"),
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    report = await admin_worker_service.get_report(session, current_user, worker_id, days)
    body = report.model_dump(mode="json")
    body["daily_resolved"] = [
        {"date": str(day.date), "resolved": day.resolved} for day in report.daily_resolved
    ]
    return body


# ── Citizens ──────────────────────────────────────────────────────────────────


@router.get("/citizens", response_model=Dict, summary="Legacy: use GET /api/v1/admin/citizens")
async def list_citizens(
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=200),
    search: Optional[str] = Query(None),
    ward: Optional[str] = Query(None),
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    citizens = await admin_citizen_service.list_citizens(
        session, current_user, PageParams(page=page, size=size), ward=ward, search=search
    )
    return {
        "items": [citizen.model_dump(mode="json") for citizen in citizens.items],
        "total": citizens.total,
        "page": page,
        "size": size,
    }


@router.get(
    "/citizens/{citizen_id}",
    response_model=Dict,
    summary="Legacy: use GET /api/v1/admin/citizens/{citizen_id}",
)
async def get_citizen(
    citizen_id: uuid.UUID,
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    citizen = await admin_citizen_service.get_citizen(session, current_user, citizen_id)
    return citizen.model_dump(mode="json")


@router.post(
    "/citizens/{citizen_id}/deactivate",
    response_model=Dict,
    summary="Legacy: use POST /api/v1/admin/citizens/{citizen_id}/deactivate",
)
async def deactivate_citizen(
    citizen_id: uuid.UUID,
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    result = await admin_citizen_service.deactivate_citizen(session, current_user, citizen_id)
    return result.model_dump(mode="json")


@router.post(
    "/citizens/{citizen_id}/reactivate",
    response_model=Dict,
    summary="Legacy: use POST /api/v1/admin/citizens/{citizen_id}/reactivate",
)
async def reactivate_citizen(
    citizen_id: uuid.UUID,
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    result = await admin_citizen_service.reactivate_citizen(session, current_user, citizen_id)
    return result.model_dump(mode="json")


# ── Sub-admin management ──────────────────────────────────────────────────────


@router.post(
    "/admins",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Legacy: use POST /api/v1/admin/admins",
)
async def create_sub_admin(
    body: SubAdminCreateRequest,
    current_user: User = Depends(
        require_role_async(UserRole.ADMIN, UserRole.DISTRICT_ADMIN, UserRole.TALUKA_ADMIN)
    ),
    session: AsyncSession = Depends(get_async_session),
) -> UserResponse:
    return await admin_account_service.create_sub_admin(session, current_user, body)


@router.get("/admins", response_model=Dict, summary="Legacy: use GET /api/v1/admin/admins")
async def list_sub_admins(
    role: Optional[str] = Query(
        None, description="Filter by role: ward_admin/taluka_admin/district_admin"
    ),
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=200),
    current_user: User = Depends(
        require_role_async(UserRole.ADMIN, UserRole.DISTRICT_ADMIN, UserRole.TALUKA_ADMIN)
    ),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    admins = await admin_account_service.list_sub_admins(
        session, current_user, PageParams(page=page, size=size), role=role
    )
    return {
        "items": [admin.model_dump() for admin in admins.items],
        "total": admins.total,
        "page": page,
        "size": size,
    }


@router.put(
    "/admins/{admin_id}",
    response_model=UserResponse,
    summary="Legacy: use PATCH /api/v1/admin/admins/{admin_id}",
)
async def update_admin(
    admin_id: uuid.UUID,
    body: SubAdminUpdateRequest,
    current_user: User = Depends(
        require_role_async(UserRole.ADMIN, UserRole.DISTRICT_ADMIN, UserRole.TALUKA_ADMIN)
    ),
    session: AsyncSession = Depends(get_async_session),
) -> UserResponse:
    return await admin_account_service.update_sub_admin(session, current_user, admin_id, body)


# ── Role management ───────────────────────────────────────────────────────────


@router.patch(
    "/users/{user_id}/role",
    response_model=UserResponse,
    summary="Legacy: use PATCH /api/v1/admin/users/{user_id}/role",
)
async def change_user_role(
    user_id: uuid.UUID,
    role: str = Query(
        ..., description="New role: citizen/worker/ward_admin/taluka_admin/district_admin/admin"
    ),
    current_user: User = Depends(require_role_async(UserRole.ADMIN)),
    session: AsyncSession = Depends(get_async_session),
) -> UserResponse:
    if role not in set(UserRole):
        raise HTTPException(
            status_code=400, detail=f"Invalid role. Must be one of: {', '.join(UserRole)}"
        )
    return await admin_account_service.change_role(
        session, current_user, user_id, UserRoleChangeRequest(role=UserRole(role))
    )


# ── Admin Override Access ──────────────────────────────────────────────────────
# ADMIN ROLES AUDIT - GAP #3: Cross-Admin Data Visibility Override
# Allows super-admins to grant temporary access to data outside normal scope with audit logging


@router.post("/overrides/grant", summary="Legacy: use POST /api/v1/admin/overrides")
async def grant_override_access(
    body: OverrideGrantRequest,
    current_user: User = Depends(require_role_async(UserRole.ADMIN)),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    override = await admin_override_service.grant_override(session, current_user, body)
    return {
        "status": "success",
        "override_id": str(override.id),
        "message": f"Override granted until {override.override_until or 'manually revoked'}",
        "target_admin": override.admin_name,
        "scope_level": override.scope_level,
        "target_scope_id": str(override.target_scope_id),
        "expires_at": override.override_until.isoformat() if override.override_until else None,
    }


@router.get("/overrides/active", summary="Legacy: use GET /api/v1/admin/overrides")
async def list_active_overrides(
    admin_id: Optional[uuid.UUID] = Query(None, description="Filter by admin"),
    page: int = Query(1, ge=1, description="Page number"),
    size: int = Query(20, ge=1, le=100, description="Page size"),
    current_user: User = Depends(require_role_async(UserRole.ADMIN)),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    overrides = await admin_override_service.list_live_overrides(
        session, PageParams(page=page, size=size), admin_id=admin_id
    )
    return {
        "status": "success",
        "count": len(overrides.items),
        "total": overrides.total,
        "page": page,
        "size": size,
        "items": [
            {
                "id": str(item.id),
                "admin_name": item.admin_name,
                "target_scope": f"{item.scope_level}:{item.target_scope_id}",
                "reason": item.reason,
                "override_until": item.override_until.isoformat() if item.override_until else None,
            }
            for item in overrides.items
        ],
    }


@router.post(
    "/overrides/{override_id}/revoke",
    summary="Legacy: use POST /api/v1/admin/overrides/{override_id}/revoke",
)
async def revoke_admin_override(
    override_id: uuid.UUID,
    current_user: User = Depends(require_role_async(UserRole.ADMIN)),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    override = await admin_override_service.revoke_override(session, current_user, override_id)
    return {
        "status": "success",
        "message": "Override successfully revoked",
        "override_id": str(override_id),
        "revoked_at": override.revoked_at.isoformat() if override.revoked_at else None,
    }


@router.get("/overrides/audit-log", summary="Legacy: use GET /api/v1/admin/overrides/audit-log")
async def get_override_audit_log(
    admin_id: Optional[uuid.UUID] = Query(None, description="Filter by admin"),
    page: int = Query(1, ge=1, description="Page number"),
    size: int = Query(50, ge=1, le=100, description="Page size"),
    current_user: User = Depends(require_role_async(UserRole.ADMIN)),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    log = await admin_override_service.list_audit_log(
        session, PageParams(page=page, size=size), admin_id=admin_id
    )
    return {
        "status": "success",
        "count": len(log.items),
        "total": log.total,
        "page": page,
        "size": size,
        "items": [entry.model_dump(mode="json") for entry in log.items],
    }


# ── Admin Messaging ────────────────────────────────────────────────────────────
# ADMIN ROLES AUDIT - GAP #1: Admin-to-Admin Communication
# Messaging system for inter-admin coordination across hierarchy


def _legacy_message(message: AdminMessageResponse, *, received: bool) -> dict:
    """The old list item shape: the other party by name and role, and the time under its old key."""
    other = message.sender if received else message.receiver
    return {
        "id": str(message.id),
        "from" if received else "to": other.name,
        "sender_role" if received else "receiver_role": other.role,
        "subject": message.subject,
        "preview": message.preview,
        "message_type": message.message_type,
        "is_urgent": message.is_urgent,
        "is_read": message.is_read,
        "received_at" if received else "sent_at": message.created_at.isoformat(),
        "related_resource": (
            message.related_resource.model_dump(mode="json") if message.related_resource else None
        ),
    }


@router.post("/messages", summary="Legacy: use POST /api/v1/admin/messages")
async def send_message(
    body: AdminMessageSendRequest,
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    message = await admin_message_service.send_message(session, current_user, body)
    return {
        "status": "success",
        "message_id": str(message.id),
        "receiver": message.receiver.name,
        "sent_at": message.created_at.isoformat(),
        "subject": message.subject,
    }


@router.get("/messages/inbox", summary="Legacy: use GET /api/v1/admin/messages/inbox")
async def get_inbox_messages(
    unread_only: bool = Query(False, description="Show unread messages only"),
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    inbox = await admin_message_service.list_inbox(
        session, current_user, PageParams(page=page, size=size), unread_only=unread_only
    )
    return {
        "status": "success",
        "total": inbox.total,
        "page": page,
        "size": size,
        "messages": [_legacy_message(message, received=True) for message in inbox.items],
    }


@router.get("/messages/unread/count", summary="Legacy: use GET /api/v1/admin/messages/unread-count")
async def get_unread_count(
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    unread = await admin_message_service.count_unread(session, current_user)
    return {"status": "success", "unread_count": unread}


@router.get("/messages/sent", summary="Legacy: use GET /api/v1/admin/messages/sent")
async def get_sent_messages(
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    sent = await admin_message_service.list_sent(
        session, current_user, PageParams(page=page, size=size)
    )
    return {
        "status": "success",
        "total": sent.total,
        "page": page,
        "size": size,
        "messages": [_legacy_message(message, received=False) for message in sent.items],
    }


@router.get("/messages/{message_id}", summary="Legacy: use GET /api/v1/admin/messages/{message_id}")
async def get_message(
    message_id: uuid.UUID,
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    message = await admin_message_service.read_message(session, current_user, message_id)
    return {
        "status": "success",
        "id": str(message.id),
        "from": message.sender.model_dump(mode="json"),
        "to": message.receiver.model_dump(mode="json"),
        "subject": message.subject,
        "body": message.body,
        "message_type": message.message_type,
        "is_urgent": message.is_urgent,
        "is_read": message.is_read,
        "created_at": message.created_at.isoformat(),
        "related_resource": (
            message.related_resource.model_dump(mode="json") if message.related_resource else None
        ),
    }


# ── Announcements ─────────────────────────────────────────────────────────────


@router.post(
    "/announcements",
    status_code=status.HTTP_201_CREATED,
    summary="Legacy: use POST /api/v1/admin/announcements",
)
async def create_announcement(
    body: AnnouncementCreateRequest,
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    announcement = await admin_announcement_service.create_announcement(session, current_user, body)
    return announcement.model_dump(mode="json")


@router.get("/announcements", summary="Legacy: use GET /api/v1/admin/announcements")
async def list_announcements(
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=200),
    active_only: bool = Query(True, description="Exclude expired announcements"),
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    announcements = await admin_announcement_service.list_for_admin(
        session, current_user, PageParams(page=page, size=size), active_only=active_only
    )
    return {
        "items": [item.model_dump(mode="json") for item in announcements.items],
        "total": announcements.total,
        "page": page,
        "size": size,
    }


@router.patch(
    "/announcements/{announcement_id}",
    summary="Legacy: use PATCH /api/v1/admin/announcements/{announcement_id}",
)
async def update_announcement(
    announcement_id: uuid.UUID,
    body: AnnouncementUpdateRequest,
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    announcement = await admin_announcement_service.update_announcement(
        session, current_user, announcement_id, body
    )
    return announcement.model_dump(mode="json")


@router.delete(
    "/announcements/{announcement_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Legacy: use DELETE /api/v1/admin/announcements/{announcement_id}",
)
async def delete_announcement(
    announcement_id: uuid.UUID,
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> None:
    await admin_announcement_service.delete_announcement(session, current_user, announcement_id)


# ── Flags / moderation ────────────────────────────────────────────────────────


@router.get("/flags")
def list_flags(
    status_filter: Optional[str] = Query(
        None, alias="status", description="pending|reviewed|dismissed"
    ),
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=200),
    current_user: User = Depends(require_any_admin),
    db: Session = Depends(get_db),
):
    """List content flags/reports for moderation. **Roles**: any admin (scoped).

    Scoped to the admin's jurisdiction. This returned every flag in the system
    to any of the four admin roles, so a single-ward moderator saw — and could
    act on — reports from every ward in the state.
    """
    try:
        query = db.query(IssueFlag)
        allowed = scoped_issue_ids(current_user, db)
        if allowed is not None:
            query = query.filter(IssueFlag.issue_id.in_(allowed))
        if status_filter:
            query = query.filter(IssueFlag.status == status_filter)
        total = query.count()
        flags = (
            query.order_by(IssueFlag.created_at.desc()).offset((page - 1) * size).limit(size).all()
        )
    except Exception as e:
        logger.error(f"Error listing flags: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to fetch flags.")
    return {
        "items": [_flag_out(f) for f in flags],
        "total": total,
        "page": page,
        "size": size,
    }


@router.patch("/flags/{flag_id}")
def update_flag(
    flag_id: uuid.UUID,
    flag_status: str = Query(..., alias="status", description="reviewed|dismissed"),
    current_user: User = Depends(require_any_admin),
    db: Session = Depends(get_db),
):
    """Mark a flag as reviewed or dismissed. **Roles**: any admin."""
    if flag_status not in ("reviewed", "dismissed"):
        raise HTTPException(status_code=400, detail="status must be 'reviewed' or 'dismissed'")
    query = db.query(IssueFlag).filter(IssueFlag.id == flag_id)
    allowed = scoped_issue_ids(current_user, db)
    if allowed is not None:
        query = query.filter(IssueFlag.issue_id.in_(allowed))
    flag = query.first()
    if not flag:
        # 404 rather than 403 — an out-of-jurisdiction flag should not be
        # distinguishable from one that does not exist.
        raise HTTPException(status_code=404, detail="Flag not found")
    flag.status = flag_status
    db.commit()
    logger.info(f"Admin {current_user.id} set flag {flag_id} → {flag_status}")
    return _flag_out(flag)


# ── Heatmap ───────────────────────────────────────────────────────────────────


@router.get("/heatmap", response_model=List[Dict])
def get_heatmap(
    issue_type: Optional[str] = Query(None),
    current_user: User = Depends(require_any_admin),
    db: Session = Depends(get_db),
):
    """Heatmap data for admin map visualization. **Roles**: any admin."""
    try:
        query = apply_admin_scope(db.query(Issue), current_user, Issue)
        query = query.filter(Issue.status.in_(["open", "assigned", "in_progress"]))
        query = apply_not_deleted_filter(query)
        if issue_type:
            query = query.filter(Issue.issue_type == issue_type)
        weight_map = {"high": 3, "medium": 2, "low": 1}
        result = [
            {
                "lat": i.latitude,
                "lng": i.longitude,
                "weight": weight_map.get(i.severity, 1),
                "issue_type": i.issue_type,
                "id": str(i.id),
                "is_sos": i.is_sos,
                "address": i.address,
                "ward_name": i.ward,
                "status": i.status,
                "description": i.description,
            }
            for i in query.all()
        ]
    except Exception as e:
        logger.error(f"Error fetching heatmap: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to fetch heatmap data.")
    return result


# ── Heatmap Time Machine ─────────────────────────────────────────────────────


@router.get("/heatmap/timemachine", response_model=List[Dict])
def heatmap_time_machine(
    start_date: str = Query(..., description="Start date (YYYY-MM-DD)"),
    end_date: str = Query(..., description="End date (YYYY-MM-DD)"),
    # ge=1: with no lower bound, interval_days=0 made `current += timedelta(days=0)`
    # loop forever appending a snapshot dict each pass, until the process was
    # OOM-killed. One GET from any admin role took the pod down.
    interval_days: int = Query(1, ge=1, le=365, description="Interval in days for each snapshot"),
    issue_type: Optional[str] = Query(None),
    current_user: User = Depends(require_any_admin),
    db: Session = Depends(get_db),
):
    """Heatmap Time Machine — Returns snapshots of issue state over a date range.

    Allows admins to visualize how issues appeared and were resolved over time
    (e.g., watching a cluster of potholes disappear over a 2-week period).

    **Roles**: any admin.

    Returns:
        List of snapshots, each containing date and active issue positions.
    """
    try:
        from datetime import datetime as dt

        start = dt.strptime(start_date, "%Y-%m-%d")
        end = dt.strptime(end_date, "%Y-%m-%d")

        if (end - start).days > 90:
            raise HTTPException(status_code=400, detail="Maximum range is 90 days.")

        # Fetch all issues created in the range
        issues = apply_admin_scope(db.query(Issue), current_user, Issue).filter(
            Issue.created_at <= end + timedelta(days=1),
        )
        issues = apply_not_deleted_filter(issues)
        if issue_type:
            issues = issues.filter(Issue.issue_type == issue_type)
        all_issues = issues.all()

        snapshots = []
        current = start
        weight_map = {"high": 3, "medium": 2, "low": 1}

        while current <= end:
            # For each snapshot date, find issues that were active (not yet resolved)
            active = []
            for i in all_issues:
                created = i.created_at.replace(tzinfo=None) if i.created_at else None
                resolved = i.resolved_at.replace(tzinfo=None) if i.resolved_at else None

                if created and created <= current:
                    if resolved is None or resolved > current:
                        active.append(
                            {
                                "lat": i.latitude,
                                "lng": i.longitude,
                                "weight": weight_map.get(i.severity, 1),
                                "issue_type": i.issue_type,
                                "id": str(i.id),
                                "status": i.status,
                            }
                        )

            snapshots.append(
                {
                    "date": current.strftime("%Y-%m-%d"),
                    "active_count": len(active),
                    "points": active,
                }
            )
            current += timedelta(days=interval_days)

        logger.info(
            f"Heatmap time machine: {len(snapshots)} snapshots from {start_date} to {end_date}"
        )
        return snapshots
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Heatmap time machine error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to generate heatmap timeline.")


# ── SOS Active Issues ─────────────────────────────────────────────────────────


@router.get("/sos/active", response_model=List[Dict])
def get_active_sos(
    current_user: User = Depends(require_any_admin),
    db: Session = Depends(get_db),
):
    """Get all active SOS / Emergency issues for the red alert banner.

    **Roles**: any admin.

    Returns:
        List of active SOS issues with location, type, and time since report.
    """
    try:
        sos_issues = (
            apply_admin_scope(db.query(Issue), current_user, Issue)
            .filter(
                Issue.is_sos == True,
                Issue.status.in_(["open", "assigned", "in_progress"]),
            )
            .order_by(Issue.created_at.desc())
        )
        sos_issues = apply_not_deleted_filter(sos_issues).all()

        now = now_utc()
        result = []
        for i in sos_issues:
            elapsed = now - i.created_at.replace(tzinfo=None)
            result.append(
                {
                    "id": str(i.id),
                    "id_short": str(i.id)[:8],
                    "issue_type": i.issue_type,
                    "status": i.status,
                    "address": i.address,
                    "ward": i.ward,
                    "latitude": i.latitude,
                    "longitude": i.longitude,
                    "created_at": i.created_at.isoformat(),
                    "minutes_ago": round(elapsed.total_seconds() / 60),
                }
            )

        logger.debug(f"Active SOS issues: {len(result)}")
        return result
    except Exception as e:
        logger.error(f"Error fetching active SOS: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to fetch SOS issues.")


# ── Squads (Multi-Worker) ────────────────────────────────────────────────────


@router.post("/squads", response_model=Dict, status_code=status.HTTP_201_CREATED)
def create_squad(
    issue_id: uuid.UUID = Query(..., description="Issue UUID to create squad for"),
    lead_worker_id: uuid.UUID = Query(..., description="Lead worker UUID"),
    assistant_ids: str = Query("", description="Comma-separated assistant worker UUIDs"),
    notes: Optional[str] = Query(None, description="Squad notes"),
    current_user: User = Depends(require_any_admin),
    db: Session = Depends(get_db),
):
    """Create a multi-worker squad for a large issue.

    Assigns a lead worker and optional assistants to collaboratively resolve
    complex issues like fallen trees or major pipe bursts.

    **Roles**: any admin.
    """
    try:
        from app.models.issue_squad import IssueSquad

        # Scoped: this assigned a lead worker to any issue in the country for
        # any of the four admin roles.
        issue = db.query(Issue).filter(Issue.id == issue_id)
        issue = apply_admin_scope(issue, current_user, Issue)
        issue = apply_not_deleted_filter(issue).first()
        if not issue:
            raise HTTPException(status_code=404, detail="Issue not found")

        # Parse assistant IDs
        parsed_assistants = []
        if assistant_ids.strip():
            parsed_assistants = [a.strip() for a in assistant_ids.split(",") if a.strip()]

        # Verify lead worker exists
        lead = db.query(User).filter(User.id == lead_worker_id, User.role == "worker").first()
        if not lead:
            raise HTTPException(status_code=404, detail="Lead worker not found")

        # Check no existing squad
        existing = db.query(IssueSquad).filter(IssueSquad.issue_id == issue_id).first()
        if existing:
            raise HTTPException(status_code=409, detail="Squad already exists for this issue")

        squad = IssueSquad(
            issue_id=issue_id,
            lead_worker_id=lead_worker_id,
            assistant_ids=parsed_assistants,
            notes=notes,
        )
        db.add(squad)

        # Also assign lead worker to the issue
        issue.assigned_worker_id = lead_worker_id
        if issue.status == "open":
            issue.status = "assigned"

        db.commit()
        db.refresh(squad)

        # Notify all squad members
        from app.services.notification_service import notify

        all_worker_ids = [str(lead_worker_id)] + parsed_assistants
        for wid in all_worker_ids:
            worker = db.query(User).filter(User.id == wid).first()
            if worker:
                notify(
                    db=db,
                    user_id=wid,
                    title="Squad Assignment",
                    body=f"You've been assigned to a squad for {issue.issue_type} issue in {issue.ward or 'your area'}.",
                    notification_type="assignment",
                    issue_id=str(issue.id),
                    fcm_token=worker.fcm_token,
                )

        logger.info(
            f"Squad created for issue {issue_id}: lead={lead_worker_id}, assistants={parsed_assistants}"
        )

        return {
            "id": str(squad.id),
            "issue_id": str(squad.issue_id),
            "lead_worker_id": str(squad.lead_worker_id),
            "assistant_ids": squad.assistant_ids,
            "status": squad.status,
            "notes": squad.notes,
            "created_at": squad.created_at.isoformat(),
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error creating squad: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to create squad.")


@router.get("/squads/{issue_id}", response_model=Dict)
def get_squad(
    issue_id: uuid.UUID,
    current_user: User = Depends(require_any_admin),
    db: Session = Depends(get_db),
):
    """Get squad details for an issue. **Roles**: any admin."""
    # The issue must be inside the admin's scope; outside it the squad does not
    # exist as far as this admin is concerned. Checked before the try, whose
    # `except Exception` would turn the 404 into a 500.
    get_readable_issue_or_404(db, issue_id, current_user)
    try:
        from app.models.issue_squad import IssueSquad

        squad = db.query(IssueSquad).filter(IssueSquad.issue_id == issue_id).first()
        if not squad:
            raise HTTPException(status_code=404, detail="No squad found for this issue")

        # One query for the lead and every assistant, instead of one per person.
        # assistant_ids is a JSON column, so its ids come back as strings.
        assistant_ids = [uuid.UUID(str(assistant_id)) for assistant_id in squad.assistant_ids]
        member_ids = [squad.lead_worker_id, *assistant_ids]
        members = {
            member.id: member for member in db.query(User).filter(User.id.in_(member_ids)).all()
        }
        lead = members.get(squad.lead_worker_id)
        assistants = [
            {"id": str(member.id), "name": member.name, "phone": member.phone}
            for member in (members.get(assistant_id) for assistant_id in assistant_ids)
            if member is not None
        ]

        return {
            "id": str(squad.id),
            "issue_id": str(squad.issue_id),
            "lead_worker": {"id": str(lead.id), "name": lead.name, "phone": lead.phone}
            if lead
            else None,
            "assistants": assistants,
            "status": squad.status,
            "notes": squad.notes,
            "created_at": squad.created_at.isoformat(),
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error fetching squad: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to fetch squad.")


# ── Geofences (legacy adapters: use /api/v1/admin/geofences) ──────────────────

LEGACY_GEOFENCE_HISTORY_NOTE = "migration b0c1d2e3f4 — earlier broadcasts were not recorded"


@router.get(
    "/geofences",
    response_model=PageResponse[GeofenceResponse],
    summary="Legacy: use GET /api/v1/admin/geofences",
)
async def list_geofences(
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=200),
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> PageResponse[GeofenceResponse]:
    return await admin_geofence_service.list_geofences(
        session, current_user, PageParams(page=page, size=size)
    )


@router.post(
    "/geofences",
    response_model=GeofenceResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Legacy: use POST /api/v1/admin/geofences",
)
async def create_geofence(
    body: GeofenceCreateRequest,
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> GeofenceResponse:
    return await admin_geofence_service.create_geofence(session, current_user, body)


@router.patch(
    "/geofences/{geofence_id}",
    response_model=GeofenceResponse,
    summary="Legacy: use PATCH /api/v1/admin/geofences/{geofence_id}",
)
async def update_geofence(
    geofence_id: uuid.UUID,
    body: GeofenceUpdateRequest,
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> GeofenceResponse:
    return await admin_geofence_service.update_geofence(session, current_user, geofence_id, body)


@router.get(
    "/geofences/{geofence_id}/workers",
    response_model=dict,
    summary="Legacy: use GET /api/v1/admin/geofences/{geofence_id}/workers",
)
async def geofence_workers(
    geofence_id: uuid.UUID,
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    """The old shape: each worker's flag is ``stale``."""
    workers = await admin_geofence_service.list_workers_in_geofence(
        session, current_user, geofence_id
    )
    body = workers.model_dump(mode="json")
    for worker in body["workers"]:
        worker["stale"] = worker.pop("is_stale")
    return body


@router.get(
    "/geofences/{geofence_id}/alerts",
    response_model=dict,
    summary="Legacy: use GET /api/v1/admin/geofences/{geofence_id}/alerts",
)
async def geofence_alerts(
    geofence_id: uuid.UUID,
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=200),
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    alerts = await admin_geofence_service.list_alerts(
        session, current_user, geofence_id, PageParams(page=page, size=size)
    )
    body = alerts.model_dump(mode="json")
    body["history_since"] = LEGACY_GEOFENCE_HISTORY_NOTE
    return body


@router.delete(
    "/geofences/{geofence_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Legacy: use DELETE /api/v1/admin/geofences/{geofence_id}",
)
async def delete_geofence(
    geofence_id: uuid.UUID,
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> None:
    await admin_geofence_service.delete_geofence(session, current_user, geofence_id)


# ── Analytics ─────────────────────────────────────────────────────────────────


@router.get(
    "/analytics",
    response_model=Dict,
    summary="Legacy: use GET /api/v1/admin/analytics",
)
async def get_analytics(
    days: int = Query(30, ge=7, le=90),
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    """The old shape: ``top_wards`` items are ``{"ward", "count"}``."""
    analytics = await admin_insight_service.get_analytics(session, current_user, days)
    body = analytics.model_dump(mode="json")
    body["top_wards"] = [{"ward": item.key, "count": item.count} for item in analytics.top_wards]
    return body


@router.get(
    "/insights",
    response_model=dict,
    summary="Legacy: use GET /api/v1/admin/insights",
)
async def get_insights(
    days: int = Query(30, ge=7, le=90, description="Length of the current period"),
    narrative: bool = Query(
        True, description="Include a written summary if a provider is configured"
    ),
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    insights = await admin_insight_service.get_insights(
        session, current_user, days, with_narrative=narrative
    )
    return insights.model_dump(mode="json")


@router.post(
    "/notifications/geofence",
    response_model=dict,
    status_code=status.HTTP_200_OK,
    summary="Legacy: use POST /api/v1/admin/geofence-alerts",
)
async def send_geofence_notification(
    title: str = Query(..., min_length=1, max_length=ALERT_TITLE_MAX_LENGTH),
    body: str = Query(..., min_length=1, max_length=ALERT_BODY_MAX_LENGTH),
    geofence_id: Optional[uuid.UUID] = Query(None),
    latitude: Optional[float] = Query(None, ge=-90, le=90),
    longitude: Optional[float] = Query(None, ge=-180, le=180),
    radius_km: Optional[float] = Query(None, gt=0, le=MAX_GEOFENCE_RADIUS_KM),
    location_lat: Optional[float] = Query(None, ge=-90, le=90),
    location_lng: Optional[float] = Query(None, ge=-180, le=180),
    current_user: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    """The old shape, from query parameters; supplying both or neither aim is a 400."""
    try:
        request = GeofenceAlertCreateRequest(
            title=title,
            body=body,
            geofence_id=geofence_id,
            latitude=latitude,
            longitude=longitude,
            radius_km=radius_km,
            location_lat=location_lat,
            location_lng=location_lng,
        )
    except PydanticValidationError as error:
        raise InvalidRequestError(error.errors()[0]["msg"]) from error
    alert = await admin_geofence_service.send_alert(session, current_user, request)
    return {
        "success": True,
        "alert_id": str(alert.id),
        "citizens_notified": alert.recipients_notified,
        "citizens_failed": alert.recipients_failed,
        "geofence": {
            "center": {"latitude": alert.latitude, "longitude": alert.longitude},
            "radius_km": alert.radius_km,
        },
    }


# ── Private helpers ───────────────────────────────────────────────────────────


def scoped_issue_ids(current_user: User, db: Session):
    """Subquery of the issue IDs this admin may act on.

    Several admin resources — flags, disputes, squads, surveys — are not
    themselves geographic but hang off an issue that is. Filtering them by
    ``<model>.issue_id.in_(scoped_issue_ids(...))`` gives them the same
    jurisdiction boundary as the issue list, in one place.

    Returns ``None`` for a super-admin, meaning "no restriction" — callers
    should skip the filter entirely rather than applying an always-true one.
    """
    if current_user.role == "admin":
        return None
    return apply_admin_scope(db.query(Issue.id), current_user, Issue).scalar_subquery()


def _flag_out(f: IssueFlag) -> dict:
    return {
        "id": str(f.id),
        "reporter_id": str(f.reporter_id),
        "issue_id": str(f.issue_id) if f.issue_id else None,
        "comment_id": str(f.comment_id) if f.comment_id else None,
        "reason": f.reason,
        "details": f.details,
        "status": f.status,
        "created_at": f.created_at.isoformat() if f.created_at else None,
    }

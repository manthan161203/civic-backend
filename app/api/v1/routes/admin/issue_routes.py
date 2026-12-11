"""``/api/v1/admin/issues``: the issues in the admin's area, and what the admin does with them."""

import uuid
from typing import Any, Optional

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import ADMIN_ROLES, IssuePriority, IssueSeverity, IssueStatus
from app.core.database import get_async_session
from app.core.deps import require_role_async
from app.core.pagination import PageParams, build_page, get_page_params
from app.models.user_model import User
from app.repositories.admin_issue_repository import AdminIssueFilters
from app.schemas.admin_issue_schemas import (
    AiFlag,
    AutoAssignOpenResponse,
    BlockResponseRequest,
    BulkIssueActionRequest,
    BulkIssueActionResponse,
    BulkUnblockRequest,
    BulkUnblockResponse,
    IssueAssignRequest,
    IssueUnblockRequest,
)
from app.schemas.api_response_schemas import ApiResponse, PageResponse
from app.schemas.issue_schemas import IssueAdminResponse
from app.schemas.admin_worker_schemas import WorkerSuggestionsResponse
from app.schemas.squad_schemas import SquadCreateRequest, SquadResponse
from app.services import (
    admin_issue_service,
    admin_squad_service,
    admin_worker_service,
    issue_export_service,
)

router = APIRouter(prefix="/admin/issues", tags=["Admin: issues"])

require_admin = require_role_async(*ADMIN_ROLES)

ADMIN_ONLY: dict[int | str, dict[str, Any]] = {
    401: {"description": "Not signed in"},
    403: {"description": "Not an admin"},
}
ISSUE_CHANGE: dict[int | str, dict[str, Any]] = {
    **ADMIN_ONLY,
    404: {"description": "No live issue with this id in your area"},
    409: {"description": "Someone else is changing this issue right now"},
}


def get_admin_issue_filters(
    status_filter: Optional[IssueStatus] = Query(None, alias="status"),
    issue_type: Optional[str] = Query(None, max_length=100),
    ward: Optional[str] = Query(None, max_length=200),
    severity: Optional[IssueSeverity] = Query(None),
    priority: Optional[IssuePriority] = Query(None),
    department: Optional[str] = Query(None, max_length=100),
    is_escalated: Optional[bool] = Query(None),
    is_blocked: Optional[bool] = Query(None),
    ai_flag: Optional[AiFlag] = Query(None, description="The insights screen's drill-down"),
    search: Optional[str] = Query(None, max_length=200, description="Description, address or ward"),
) -> AdminIssueFilters:
    """The issue list's filters, read the same way by the list and the CSV export."""
    return AdminIssueFilters(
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
    )


@router.get(
    "",
    response_model=ApiResponse[PageResponse[IssueAdminResponse]],
    summary="Live issues in your area, newest first, with filters and search",
    responses={
        **ADMIN_ONLY,
        422: {"description": "An unknown status, severity, priority or AI flag"},
    },
)
async def list_issues(
    filters: AdminIssueFilters = Depends(get_admin_issue_filters),
    page: PageParams = Depends(get_page_params),
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[PageResponse[IssueAdminResponse]]:
    return ApiResponse(data=await admin_issue_service.list_issues(session, admin, filters, page))


@router.get(
    "/blocked",
    response_model=ApiResponse[PageResponse[IssueAdminResponse]],
    summary="Blocked issues in your area, blocked longest first",
    responses=ADMIN_ONLY,
)
async def list_blocked_issues(
    page: PageParams = Depends(get_page_params),
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[PageResponse[IssueAdminResponse]]:
    issues, total = await admin_issue_service.list_blocked(
        session, admin, offset=page.offset, limit=page.size
    )
    return ApiResponse(data=build_page(issues, total, page))


@router.post(
    "/bulk-unblock",
    response_model=ApiResponse[BulkUnblockResponse],
    summary="Unblock many blocked issues in your area at once; each worker is told",
    responses={**ADMIN_ONLY, 422: {"description": "No ids, more than 500, or no notes"}},
)
async def bulk_unblock(
    body: BulkUnblockRequest,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[BulkUnblockResponse]:
    result = await admin_issue_service.unblock_many(
        session, admin, body.issue_ids, body.admin_notes
    )
    return ApiResponse(data=result)


@router.post(
    "/bulk",
    response_model=ApiResponse[BulkIssueActionResponse],
    summary="Close, escalate, assign or reprioritise many issues in your area at once",
    responses={
        **ADMIN_ONLY,
        400: {"description": "The worker is offline or not taking work"},
        403: {"description": "Not an admin, or the worker is outside your area"},
        404: {"description": "No such active worker"},
        409: {"description": "Someone else is changing one of these issues right now"},
        422: {"description": "No ids, more than 100, an unknown action or priority"},
    },
)
async def act_on_many_issues(
    body: BulkIssueActionRequest,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[BulkIssueActionResponse]:
    return ApiResponse(data=await admin_issue_service.act_on_many(session, admin, body))


@router.post(
    "/auto-assign-open",
    response_model=ApiResponse[AutoAssignOpenResponse],
    summary="Route open, unassigned issues in your area to workers, escalated first",
    responses=ADMIN_ONLY,
)
async def auto_assign_open_issues(
    limit: int = Query(50, ge=1, le=200, description="Most issues to try in one call"),
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[AutoAssignOpenResponse]:
    return ApiResponse(data=await admin_issue_service.auto_assign_open(session, admin, limit))


@router.get(
    "/export",
    response_class=Response,
    summary="Live issues in your area as CSV, newest first (at most 50,000 rows)",
    responses={
        **ADMIN_ONLY,
        200: {
            "content": {"text/csv": {}},
            "description": "X-Export-Truncated: true when there were more rows",
        },
        422: {
            "description": "An unknown status, severity, priority or AI flag, or days outside 1-365"
        },
    },
)
async def export_issues(
    filters: AdminIssueFilters = Depends(get_admin_issue_filters),
    days: int = Query(30, ge=1, le=365),
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> Response:
    export = await issue_export_service.export_issues(session, admin, filters, days=days)
    return csv_response(export)


def csv_response(export: issue_export_service.IssueExport) -> Response:
    return Response(
        content=export.csv_text,
        media_type="text/csv",
        headers={
            "Content-Disposition": "attachment; filename=issues_export.csv",
            "X-Export-Truncated": "true" if export.is_truncated else "false",
        },
    )


# Registered after every static GET path above ("/blocked", "/export"), which it would swallow.
@router.get(
    "/{issue_id}",
    response_model=ApiResponse[IssueAdminResponse],
    summary="One live issue in your area, in the shape the issue list uses",
    responses={**ADMIN_ONLY, 404: {"description": "No live issue with this id in your area"}},
)
async def get_issue(
    issue_id: uuid.UUID,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[IssueAdminResponse]:
    return ApiResponse(data=await admin_issue_service.get_issue(session, admin, issue_id))


@router.post(
    "/{issue_id}/assign",
    response_model=ApiResponse[IssueAdminResponse],
    summary="Assign or reassign the issue to a worker in your area",
    responses={
        **ISSUE_CHANGE,
        400: {
            "description": "The issue is finished, or the worker is offline, unavailable, full, "
            "or turned it down"
        },
        403: {"description": "Not an admin, or the worker is outside your area"},
    },
)
async def assign_worker(
    issue_id: uuid.UUID,
    body: IssueAssignRequest,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[IssueAdminResponse]:
    issue = await admin_issue_service.assign_worker(session, admin, issue_id, body.worker_id)
    return ApiResponse(data=issue)


@router.get(
    "/{issue_id}/worker-suggestions",
    response_model=ApiResponse[WorkerSuggestionsResponse],
    summary="Workers who could take the issue, best first, each with the reasons",
    responses={
        **ADMIN_ONLY,
        400: {"description": "The issue is resolved or closed"},
        404: {"description": "No live issue with this id in your area"},
    },
)
async def suggest_workers(
    issue_id: uuid.UUID,
    explain: bool = Query(False, description="Add a written explanation of the ranking"),
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[WorkerSuggestionsResponse]:
    suggestions = await admin_worker_service.suggest_workers(
        session, admin, issue_id, explain=explain
    )
    return ApiResponse(data=suggestions)


@router.post(
    "/{issue_id}/escalate",
    response_model=ApiResponse[IssueAdminResponse],
    summary="Escalate the issue",
    responses={**ISSUE_CHANGE, 400: {"description": "Already escalated"}},
)
async def escalate_issue(
    issue_id: uuid.UUID,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[IssueAdminResponse]:
    return ApiResponse(data=await admin_issue_service.escalate_issue(session, admin, issue_id))


@router.post(
    "/{issue_id}/unblock",
    response_model=ApiResponse[IssueAdminResponse],
    summary="Clear the block on the issue and tell its worker",
    responses={**ISSUE_CHANGE, 400: {"description": "The issue is not blocked"}},
)
async def unblock_issue(
    issue_id: uuid.UUID,
    body: IssueUnblockRequest,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[IssueAdminResponse]:
    issue = await admin_issue_service.unblock_issue(session, admin, issue_id, body.admin_notes)
    return ApiResponse(data=issue)


@router.post(
    "/{issue_id}/block-responses",
    response_model=ApiResponse[IssueAdminResponse],
    summary="Reply to the worker about the block (staff only); can_proceed clears it",
    responses={**ISSUE_CHANGE, 400: {"description": "The issue is not blocked"}},
)
async def respond_to_block(
    issue_id: uuid.UUID,
    body: BlockResponseRequest,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[IssueAdminResponse]:
    issue = await admin_issue_service.respond_to_block(session, admin, issue_id, body)
    return ApiResponse(data=issue)


@router.delete(
    "/{issue_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Hide the issue everywhere; the record stays for the audit trail",
    responses=ISSUE_CHANGE,
)
async def delete_issue(
    issue_id: uuid.UUID,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> None:
    await admin_issue_service.delete_issue(session, admin, issue_id)


@router.post(
    "/{issue_id}/squad",
    response_model=ApiResponse[SquadResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Put a lead worker and assistants from your area on the issue; the lead takes it",
    responses={
        **ISSUE_CHANGE,
        400: {"description": "The issue is resolved or closed, or the lead turned it down"},
        404: {
            "description": "No live issue in your area, or a member is not an active worker in it"
        },
        409: {"description": "The issue already has a squad, or is being changed right now"},
        422: {"description": "A worker listed twice, or more than 10 assistants"},
    },
)
async def create_squad(
    issue_id: uuid.UUID,
    body: SquadCreateRequest,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[SquadResponse]:
    squad = await admin_squad_service.create_squad(session, admin, issue_id, body)
    return ApiResponse(data=squad)


@router.get(
    "/{issue_id}/squad",
    response_model=ApiResponse[SquadResponse],
    summary="The issue's squad",
    responses={**ADMIN_ONLY, 404: {"description": "No live issue in your area, or no squad"}},
)
async def get_squad(
    issue_id: uuid.UUID,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[SquadResponse]:
    return ApiResponse(data=await admin_squad_service.get_squad(session, admin, issue_id))

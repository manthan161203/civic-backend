"""``/api/v1/issues``: reading issues.

Static paths (``/following``, ``/search``, ``/nearby``, ``/ward-health``, ``/sla/...``)
are declared before ``/{issue_id}`` so they are not taken for an id.
"""

import uuid
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, File, Query, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import ADMIN_ROLES, IssuePriority, IssueStatus, UserRole
from app.core.database import get_async_session
from app.core.deps import get_current_user_async, require_role_async
from app.core.pagination import PageParams, get_page_params
from app.models.user_model import User
from app.schemas.api_response_schemas import ApiResponse, PageResponse
from app.schemas.issue_schemas import (
    IssueCreate,
    IssueResponse,
    IssueUpdate,
    IssueSlaResponse,
    IssueTimelineEvent,
    SlaDashboardResponse,
    WardHealthResponse,
)
from app.services import issue_command_service, issue_query_service
from app.services.issue_command_service import UploadedPhoto
from app.services.issue_query_service import IssueFilters
from app.services.ward_health_service import DEFAULT_WINDOW_DAYS

router = APIRouter(prefix="/issues", tags=["Issues"])

require_any_admin = require_role_async(*ADMIN_ROLES)
# Reporting is for citizens; the super admin may report on someone's behalf.
require_reporter = require_role_async(UserRole.CITIZEN, UserRole.ADMIN)

PhotoKindParameter = Literal["before", "after"]

MAX_NEARBY_RADIUS_KM = 20.0
DEFAULT_NEARBY_RADIUS_KM = 2.0

NOT_SIGNED_IN: dict[int | str, dict[str, Any]] = {401: {"description": "Not signed in"}}
INVALID: dict[int | str, dict[str, Any]] = {422: {"description": "The request is invalid"}}
NOT_READABLE: dict[int | str, dict[str, Any]] = {
    403: {"description": "A worker opening an issue not assigned to them"},
    404: {"description": "No such issue, or outside the admin's jurisdiction"},
}
ADMINS_ONLY: dict[int | str, dict[str, Any]] = {403: {"description": "Admins only"}}


def get_issue_filters(
    status: Optional[IssueStatus] = Query(None, description="Only issues with this status"),
    priority: Optional[IssuePriority] = Query(None, description="Only issues with this priority"),
    issue_type: Optional[str] = Query(None, max_length=50),
    ward: Optional[str] = Query(None, max_length=200),
) -> IssueFilters:
    return IssueFilters(status=status, priority=priority, issue_type=issue_type, ward=ward)


@router.get(
    "",
    response_model=ApiResponse[PageResponse[IssueResponse]],
    summary="Issues the caller may list: their own (citizen), assigned (worker), jurisdiction (admin)",
    responses={**NOT_SIGNED_IN, **INVALID},
)
async def list_issues(
    filters: IssueFilters = Depends(get_issue_filters),
    sort: Literal["newest", "oldest", "most_upvoted"] = Query("newest"),
    page: PageParams = Depends(get_page_params),
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[PageResponse[IssueResponse]]:
    issues = await issue_query_service.list_issues(session, current_user, filters, page, sort)
    return ApiResponse(data=issues)


@router.get(
    "/following",
    response_model=ApiResponse[PageResponse[IssueResponse]],
    summary="Issues the caller upvoted, other than their own",
    responses={**NOT_SIGNED_IN, **INVALID},
)
async def list_following_issues(
    page: PageParams = Depends(get_page_params),
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[PageResponse[IssueResponse]]:
    return ApiResponse(
        data=await issue_query_service.list_following_issues(session, current_user, page)
    )


@router.get(
    "/search",
    response_model=ApiResponse[PageResponse[IssueResponse]],
    summary="Search descriptions, addresses and wards among the issues the caller may list",
    responses={**NOT_SIGNED_IN, **INVALID},
)
async def search_issues(
    search_text: str = Query(..., alias="q", min_length=2, max_length=200),
    filters: IssueFilters = Depends(get_issue_filters),
    page: PageParams = Depends(get_page_params),
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[PageResponse[IssueResponse]]:
    issues = await issue_query_service.search_issues(
        session, current_user, search_text, filters, page
    )
    return ApiResponse(data=issues)


@router.get(
    "/nearby",
    response_model=ApiResponse[list[IssueResponse]],
    summary="Issues that are not closed within a radius of a point (the public map)",
    responses={**NOT_SIGNED_IN, **INVALID},
)
async def list_nearby_issues(
    latitude: float = Query(..., ge=-90, le=90),
    longitude: float = Query(..., ge=-180, le=180),
    radius_km: float = Query(DEFAULT_NEARBY_RADIUS_KM, gt=0, le=MAX_NEARBY_RADIUS_KM),
    issue_type: Optional[str] = Query(None, max_length=50),
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[list[IssueResponse]]:
    issues = await issue_query_service.list_nearby_issues(
        session, current_user, latitude, longitude, radius_km, issue_type
    )
    return ApiResponse(data=issues)


@router.get(
    "/ward-health",
    response_model=ApiResponse[WardHealthResponse],
    summary="The ward health score (0-100) over the last days",
    responses={**NOT_SIGNED_IN, **INVALID},
)
async def get_ward_health(
    ward: str = Query(..., min_length=1, max_length=200),
    days: int = Query(DEFAULT_WINDOW_DAYS, ge=1, le=365),
    _current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[WardHealthResponse]:
    return ApiResponse(data=await issue_query_service.get_ward_health(session, ward, days=days))


@router.get(
    "/sla/dashboard",
    response_model=ApiResponse[SlaDashboardResponse],
    summary="Escalated and at-risk issues and SLA compliance, in the admin's jurisdiction",
    responses={**NOT_SIGNED_IN, **ADMINS_ONLY},
)
async def get_sla_dashboard(
    admin: User = Depends(require_any_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[SlaDashboardResponse]:
    return ApiResponse(data=await issue_query_service.get_sla_dashboard(session, admin))


@router.get(
    "/sla/{issue_id}",
    response_model=ApiResponse[IssueSlaResponse],
    summary="One issue's SLA: deadline, time left, breach and escalation",
    responses={**NOT_SIGNED_IN, **ADMINS_ONLY, 404: NOT_READABLE[404]},
)
async def get_issue_sla(
    issue_id: uuid.UUID,
    admin: User = Depends(require_any_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[IssueSlaResponse]:
    return ApiResponse(data=await issue_query_service.get_issue_sla(session, issue_id, admin))


@router.get(
    "/{issue_id}",
    response_model=ApiResponse[IssueResponse],
    summary="One issue",
    responses={**NOT_SIGNED_IN, **NOT_READABLE},
)
async def get_issue(
    issue_id: uuid.UUID,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[IssueResponse]:
    return ApiResponse(data=await issue_query_service.get_issue(session, issue_id, current_user))


@router.get(
    "/{issue_id}/timeline",
    response_model=ApiResponse[list[IssueTimelineEvent]],
    summary="An issue's steps, oldest first",
    responses={**NOT_SIGNED_IN, **NOT_READABLE},
)
async def get_issue_timeline(
    issue_id: uuid.UUID,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[list[IssueTimelineEvent]]:
    return ApiResponse(
        data=await issue_query_service.get_issue_timeline(session, issue_id, current_user)
    )


# ── Writes ────────────────────────────────────────────────────────────────────


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[IssueResponse],
    summary="Report an issue; duplicates are linked, others are auto-assigned, an SOS alerts nearby citizens",
    responses={
        **NOT_SIGNED_IN,
        403: {"description": "Only citizens and the super admin report"},
        **INVALID,
    },
)
async def report_issue(
    request: IssueCreate,
    reporter: User = Depends(require_reporter),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[IssueResponse]:
    issue = await issue_command_service.report_issue(session, reporter, request)
    return ApiResponse(data=issue, message="Issue reported")


@router.post(
    "/{issue_id}/photos",
    response_model=ApiResponse[IssueResponse],
    summary="Add photos: before (the reporter, AI-classified) or after (the assigned worker or super admin)",
    responses={
        **NOT_SIGNED_IN,
        403: {"description": "Not allowed to add this kind of photo"},
        404: {"description": "No such issue"},
        422: {"description": "Not an image, too large, or too many photos"},
        503: {"description": "Photo storage is unavailable"},
    },
)
async def add_photos(
    issue_id: uuid.UUID,
    photos: list[UploadFile] = File(...),
    photo_type: PhotoKindParameter = Query("before"),
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[IssueResponse]:
    uploaded = [
        UploadedPhoto(
            filename=photo.filename or "photo",
            content_type=photo.content_type or "application/octet-stream",
            content=await photo.read(),
        )
        for photo in photos
    ]
    issue = await issue_command_service.add_photos(
        session, current_user, issue_id, photo_type, uploaded
    )
    return ApiResponse(data=issue, message="Photos added")


@router.delete(
    "/{issue_id}/photos",
    response_model=ApiResponse[IssueResponse],
    summary="Remove one photo by its URL",
    responses={
        **NOT_SIGNED_IN,
        403: {"description": "Not allowed to remove this kind of photo"},
        404: {"description": "No such issue or photo"},
    },
)
async def remove_photo(
    issue_id: uuid.UUID,
    url: str = Query(..., description="The photo URL exactly as the issue lists it"),
    photo_type: PhotoKindParameter = Query("before"),
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[IssueResponse]:
    issue = await issue_command_service.remove_photo(
        session, current_user, issue_id, photo_type, url
    )
    return ApiResponse(data=issue, message="Photo removed")


@router.patch(
    "/{issue_id}",
    response_model=ApiResponse[IssueResponse],
    summary="Change status, notes, rating, priority, department or worker, as the caller's role allows",
    responses={
        **NOT_SIGNED_IN,
        400: {"description": "An after-photo is needed to resolve this issue"},
        403: {"description": "Not the caller's issue, or outside the admin's jurisdiction"},
        404: {"description": "No such issue"},
        422: {"description": "A status change the role may not make, or an invalid value"},
    },
)
async def update_issue(
    issue_id: uuid.UUID,
    request: IssueUpdate,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[IssueResponse]:
    issue = await issue_command_service.update_issue(session, current_user, issue_id, request)
    return ApiResponse(data=issue, message="Issue updated")


@router.post(
    "/{issue_id}/reopen",
    response_model=ApiResponse[IssueResponse],
    summary="Reopen a resolved issue (its reporter, or an admin in scope) and find a worker again",
    responses={
        **NOT_SIGNED_IN,
        400: {"description": "Only resolved issues can be reopened"},
        403: {"description": "Workers cannot reopen; others only their own or in-scope issues"},
        404: {"description": "No such issue"},
    },
)
async def reopen_issue(
    issue_id: uuid.UUID,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[IssueResponse]:
    issue = await issue_command_service.reopen_issue(session, current_user, issue_id)
    return ApiResponse(data=issue, message="Issue reopened")

"""``/api/v1/admin/workers``: the workers in the admin's area.

Registered after ``admin/reward_routes.py``, whose ``/admin/workers/leaderboard`` must match
before ``/{worker_id}``.
"""

import uuid
from typing import Any, Optional

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import ADMIN_ROLES
from app.core.database import get_async_session
from app.core.deps import require_role_async
from app.core.pagination import PageParams, get_page_params
from app.models.user_model import User
from app.repositories.admin_worker_repository import WorkerFilters
from app.schemas.admin_worker_schemas import (
    AdminWorkerLocationResponse,
    WorkerCreateRequest,
    WorkerInvitationResponse,
    WorkerProfileResponse,
    WorkerReportResponse,
    WorkerUpdateRequest,
)
from app.schemas.api_response_schemas import ApiResponse, PageResponse
from app.schemas.auth_schemas import UserResponse
from app.services import admin_worker_service

router = APIRouter(prefix="/admin/workers", tags=["Admin: workers"])

require_admin = require_role_async(*ADMIN_ROLES)

ADMIN_ONLY: dict[int | str, dict[str, Any]] = {
    401: {"description": "Not signed in"},
    403: {"description": "Not an admin"},
}
ONE_WORKER: dict[int | str, dict[str, Any]] = {
    **ADMIN_ONLY,
    404: {"description": "No such worker in your area"},
}


@router.get(
    "",
    response_model=ApiResponse[PageResponse[UserResponse]],
    summary="Workers in your area: active ones by default, or the invited ones with pending_invite",
    responses=ADMIN_ONLY,
)
async def list_workers(
    is_online: Optional[bool] = Query(None),
    is_active: Optional[bool] = Query(
        True,
        description="Omit for active workers only; false for deactivated ones. "
        "Ignored with pending_invite=true",
    ),
    pending_invite: Optional[bool] = Query(
        None, description="true: invited and never signed in (these are inactive until then)"
    ),
    ward: Optional[str] = Query(None),
    department: Optional[str] = Query(None),
    search: Optional[str] = Query(None, max_length=100, description="Name or phone"),
    page: PageParams = Depends(get_page_params),
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[PageResponse[UserResponse]]:
    filters = WorkerFilters(
        is_online=is_online,
        is_active=is_active,
        pending_invite=pending_invite,
        ward=ward,
        department=department,
        search=search,
    )
    return ApiResponse(data=await admin_worker_service.list_workers(session, admin, filters, page))


@router.post(
    "",
    response_model=ApiResponse[WorkerInvitationResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Invite a worker into your area; the temporary password is returned if the email fails",
    responses={
        **ADMIN_ONLY,
        403: {"description": "Not an admin, or the ward is outside your area"},
        404: {"description": "No such ward"},
        409: {"description": "The phone or email is already registered"},
        422: {"description": "The phone is not +91 and ten digits"},
    },
)
async def create_worker(
    body: WorkerCreateRequest,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[WorkerInvitationResponse]:
    return ApiResponse(data=await admin_worker_service.create_worker(session, admin, body))


@router.get(
    "/locations",
    response_model=ApiResponse[list[AdminWorkerLocationResponse]],
    summary="Last known positions of the active workers in your area",
    responses=ADMIN_ONLY,
)
async def list_locations(
    online_only: bool = Query(True),
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[list[AdminWorkerLocationResponse]]:
    locations = await admin_worker_service.list_locations(session, admin, online_only=online_only)
    return ApiResponse(data=locations)


@router.get(
    "/{worker_id}",
    response_model=ApiResponse[WorkerProfileResponse],
    summary="A worker's profile and task counts",
    responses=ONE_WORKER,
)
async def get_worker(
    worker_id: uuid.UUID,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[WorkerProfileResponse]:
    return ApiResponse(
        data=await admin_worker_service.get_worker_profile(session, admin, worker_id)
    )


@router.patch(
    "/{worker_id}",
    response_model=ApiResponse[UserResponse],
    summary="Change a worker's details; is_active false deactivates them",
    responses={
        **ONE_WORKER,
        403: {"description": "Not an admin, or the new ward is outside your area"},
        409: {"description": "The phone is already in use"},
    },
)
async def update_worker(
    worker_id: uuid.UUID,
    body: WorkerUpdateRequest,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[UserResponse]:
    return ApiResponse(
        data=await admin_worker_service.update_worker(session, admin, worker_id, body)
    )


@router.post(
    "/{worker_id}/deactivate",
    response_model=ApiResponse[UserResponse],
    summary="Deactivate a worker; every session ends and pushes stop",
    responses=ONE_WORKER,
)
async def deactivate_worker(
    worker_id: uuid.UUID,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[UserResponse]:
    return ApiResponse(data=await admin_worker_service.deactivate_worker(session, admin, worker_id))


@router.post(
    "/{worker_id}/reactivate",
    response_model=ApiResponse[UserResponse],
    summary="Reactivate a worker",
    responses=ONE_WORKER,
)
async def reactivate_worker(
    worker_id: uuid.UUID,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[UserResponse]:
    return ApiResponse(data=await admin_worker_service.reactivate_worker(session, admin, worker_id))


@router.post(
    "/{worker_id}/invitation",
    response_model=ApiResponse[WorkerInvitationResponse],
    summary="A new temporary password, re-sent; for a worker who has not signed in yet",
    responses={**ONE_WORKER, 409: {"description": "Already signed in, or no email on file"}},
)
async def resend_invitation(
    worker_id: uuid.UUID,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[WorkerInvitationResponse]:
    return ApiResponse(data=await admin_worker_service.resend_invitation(session, admin, worker_id))


@router.get(
    "/{worker_id}/location",
    response_model=ApiResponse[AdminWorkerLocationResponse],
    summary="A worker's last known position",
    responses=ONE_WORKER,
)
async def get_location(
    worker_id: uuid.UUID,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[AdminWorkerLocationResponse]:
    return ApiResponse(data=await admin_worker_service.get_location(session, admin, worker_id))


@router.get(
    "/{worker_id}/report",
    response_model=ApiResponse[WorkerReportResponse],
    summary="A worker's issues created in the period, finished counted as on every board",
    responses={**ONE_WORKER, 422: {"description": "days outside 1-365"}},
)
async def get_report(
    worker_id: uuid.UUID,
    days: int = Query(30, ge=1, le=365),
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[WorkerReportResponse]:
    return ApiResponse(data=await admin_worker_service.get_report(session, admin, worker_id, days))

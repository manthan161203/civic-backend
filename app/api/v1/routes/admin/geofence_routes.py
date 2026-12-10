"""``/api/v1/admin/geofences`` and ``/api/v1/admin/geofence-alerts``: zones and broadcasts."""

import uuid
from typing import Any

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import ADMIN_ROLES
from app.core.database import get_async_session
from app.core.deps import require_role_async
from app.core.pagination import PageParams, get_page_params
from app.models.user_model import User
from app.schemas.api_response_schemas import ApiResponse, PageResponse
from app.schemas.geofence_schemas import (
    GeofenceAlertCreateRequest,
    GeofenceAlertResponse,
    GeofenceCreateRequest,
    GeofenceResponse,
    GeofenceUpdateRequest,
    GeofenceWorkersResponse,
)
from app.services import admin_geofence_service

router = APIRouter(prefix="/admin", tags=["Admin: geofences"])

require_admin = require_role_async(*ADMIN_ROLES)

ADMIN_ONLY: dict[int | str, dict[str, Any]] = {
    401: {"description": "Not signed in"},
    403: {"description": "Not an admin, or an admin with no area assigned"},
}
ZONE_IN_AREA: dict[int | str, dict[str, Any]] = {
    **ADMIN_ONLY,
    404: {"description": "No such zone in your area"},
}


@router.get(
    "/geofences",
    response_model=ApiResponse[PageResponse[GeofenceResponse]],
    summary="Zones in your area, newest first; state-level zones only for the super admin",
    responses=ADMIN_ONLY,
)
async def list_geofences(
    page: PageParams = Depends(get_page_params),
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[PageResponse[GeofenceResponse]]:
    return ApiResponse(data=await admin_geofence_service.list_geofences(session, admin, page))


@router.post(
    "/geofences",
    response_model=ApiResponse[GeofenceResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Draw a zone in your area (the super admin may choose its place)",
    responses={
        **ADMIN_ONLY,
        404: {"description": "No such ward, taluka or district"},
        409: {"description": "Overlaps a zone in your area"},
    },
)
async def create_geofence(
    body: GeofenceCreateRequest,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[GeofenceResponse]:
    return ApiResponse(data=await admin_geofence_service.create_geofence(session, admin, body))


@router.patch(
    "/geofences/{geofence_id}",
    response_model=ApiResponse[GeofenceResponse],
    summary="Rename, move or resize a zone in your area",
    responses={
        **ZONE_IN_AREA,
        400: {"description": "No fields to change"},
        409: {"description": "The moved or resized zone overlaps another in your area"},
    },
)
async def update_geofence(
    geofence_id: uuid.UUID,
    body: GeofenceUpdateRequest,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[GeofenceResponse]:
    zone = await admin_geofence_service.update_geofence(session, admin, geofence_id, body)
    return ApiResponse(data=zone)


@router.delete(
    "/geofences/{geofence_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a zone in your area; its broadcast history is kept",
    responses=ZONE_IN_AREA,
)
async def delete_geofence(
    geofence_id: uuid.UUID,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> None:
    await admin_geofence_service.delete_geofence(session, admin, geofence_id)


@router.get(
    "/geofences/{geofence_id}/workers",
    response_model=ApiResponse[GeofenceWorkersResponse],
    summary="Workers in your area last seen inside the zone, nearest first, with fix age",
    responses=ZONE_IN_AREA,
)
async def list_workers_in_geofence(
    geofence_id: uuid.UUID,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[GeofenceWorkersResponse]:
    workers = await admin_geofence_service.list_workers_in_geofence(session, admin, geofence_id)
    return ApiResponse(data=workers)


@router.get(
    "/geofences/{geofence_id}/alerts",
    response_model=ApiResponse[PageResponse[GeofenceAlertResponse]],
    summary="Broadcasts sent to a zone, newest first",
    responses=ZONE_IN_AREA,
)
async def list_geofence_alerts(
    geofence_id: uuid.UUID,
    page: PageParams = Depends(get_page_params),
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[PageResponse[GeofenceAlertResponse]]:
    alerts = await admin_geofence_service.list_alerts(session, admin, geofence_id, page)
    return ApiResponse(data=alerts)


@router.post(
    "/geofence-alerts",
    response_model=ApiResponse[GeofenceAlertResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Notify citizens and workers inside a zone or a circle, within your area",
    responses={
        **ADMIN_ONLY,
        400: {"description": "The zone is larger than the broadcast limit"},
        404: {"description": "No such zone in your area"},
        422: {"description": "Neither a zone nor a full circle, or both"},
    },
)
async def send_geofence_alert(
    body: GeofenceAlertCreateRequest,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[GeofenceAlertResponse]:
    alert = await admin_geofence_service.send_alert(session, admin, body)
    return ApiResponse(data=alert, message=f"Queued for {alert.recipients_notified} people.")

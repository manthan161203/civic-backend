"""Geofences admins draw, the workers inside them, and broadcasts to the people inside them.

- A zone belongs to a place: the super admin may choose one (none means state-level),
  anyone else gets their own area, whatever they send. Zones outside the admin's area,
  override grants included, read as 404 so they cannot be enumerated.
- No two zones an admin can see may overlap, on create and on every move or resize.
- A broadcast reaches active citizens and workers with a device whose last location is in
  the circle and, for a scoped admin, who live in their area. Before, an admin could aim an
  ad-hoc 50 km circle at another district. The notifications, the pushes and the alert
  record are written in one transaction; the jobs process sends the pushes.
"""

import uuid
from typing import Optional

from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import LocationLevel, UserRole
from app.constants.outbox import OutboxKind
from app.core.config import settings
from app.core.exceptions import (
    AuthorizationError,
    ConflictError,
    InvalidRequestError,
    ResourceNotFoundError,
)
from app.core.logger import get_logger
from app.core.pagination import PageParams, build_page
from app.core.time import now_utc
from app.models.geofence_alert_model import GeofenceAlert
from app.models.geofence_model import Geofence
from app.models.notification_model import Notification
from app.models.outbox_message_model import OutboxMessage
from app.models.user_model import User
from app.repositories.geofence_repository import GeofenceRepository
from app.schemas.api_response_schemas import PageResponse
from app.schemas.geofence_schemas import (
    GeofenceAlertCreateRequest,
    GeofenceAlertResponse,
    GeofenceCreateRequest,
    GeofenceResponse,
    GeofenceSummary,
    GeofenceUpdateRequest,
    GeofenceWorkerResponse,
    GeofenceWorkersResponse,
)
from app.services.geofence_utils import MAX_GEOFENCE_RADIUS_KM, check_geofences_intersect
from app.services.location_service import resolve_place_in_admin_scope
from app.utils.geo_math import bounding_box, haversine_km

logger = get_logger(__name__)

# A location fix older than this is still listed, but flagged: past half an hour "last
# seen here" stops meaning "is here".
STALE_AFTER_MINUTES = 30
MAX_WORKERS_LISTED = 500
OVERLAP_NAMES_SHOWN = 3
SYSTEM_NOTIFICATION_TYPE = "system"

PlaceIds = tuple[Optional[uuid.UUID], Optional[uuid.UUID], Optional[uuid.UUID]]


def to_geofence_response(
    geofence: Geofence, *, created_by_name: Optional[str] = None
) -> GeofenceResponse:
    """``created_by_name`` stands in for the relationship, which is loaded only on reads."""
    return GeofenceResponse(
        id=geofence.id,
        name=geofence.name,
        latitude=geofence.latitude,
        longitude=geofence.longitude,
        radius_km=geofence.radius_km,
        created_by_name=(
            created_by_name
            if created_by_name is not None
            else (geofence.created_by.name if geofence.created_by else None)
        ),
        created_at=geofence.created_at,
        ward_id=geofence.ward_id,
        taluka_id=geofence.taluka_id,
        district_id=geofence.district_id,
    )


def to_alert_response(
    alert: GeofenceAlert, *, sent_by_name: Optional[str] = None
) -> GeofenceAlertResponse:
    return GeofenceAlertResponse(
        id=alert.id,
        geofence_id=alert.geofence_id,
        title=alert.title,
        body=alert.body,
        latitude=alert.latitude,
        longitude=alert.longitude,
        radius_km=alert.radius_km,
        recipients_notified=alert.recipients_notified,
        recipients_failed=alert.recipients_failed,
        sent_by_id=alert.sent_by_id,
        sent_by_name=(
            sent_by_name
            if sent_by_name is not None
            else (alert.sent_by.name if alert.sent_by else None)
        ),
        created_at=alert.created_at,
    )


async def _own_place(session: AsyncSession, admin: User) -> PlaceIds:
    """The admin's own ward, taluka and district; all None for the super admin."""
    if admin.role == UserRole.ADMIN:
        return None, None, None
    level, place_id = {
        UserRole.WARD_ADMIN: (LocationLevel.WARD, admin.ward_id),
        UserRole.TALUKA_ADMIN: (LocationLevel.TALUKA, admin.taluka_id),
        UserRole.DISTRICT_ADMIN: (LocationLevel.DISTRICT, admin.district_id),
    }[UserRole(admin.role)]
    if place_id is None:
        # Before, this produced a state-level zone that its own creator could not see.
        raise AuthorizationError("act", "geofences without an assigned area")
    return await resolve_place_in_admin_scope(session, admin, level, place_id)


async def _place_for_new_zone(
    session: AsyncSession, admin: User, request: GeofenceCreateRequest
) -> PlaceIds:
    if admin.role != UserRole.ADMIN:
        return await _own_place(session, admin)
    for level, place_id in (
        (LocationLevel.WARD, request.ward_id),
        (LocationLevel.TALUKA, request.taluka_id),
        (LocationLevel.DISTRICT, request.district_id),
    ):
        if place_id is not None:
            return await resolve_place_in_admin_scope(session, admin, level, place_id)
    return None, None, None


async def _raise_if_overlapping(
    repository: GeofenceRepository,
    admin: User,
    latitude: float,
    longitude: float,
    radius_km: float,
    *,
    excluding_id: Optional[uuid.UUID] = None,
) -> None:
    """409 naming the zones this circle overlaps, among those the admin can see.

    Zones outside the admin's area are not compared, so their names never leak.
    """
    # Two circles overlap only if their centres are closer than the sum of the radii.
    box = bounding_box(latitude, longitude, radius_km + MAX_GEOFENCE_RADIUS_KM)
    nearby = await repository.list_near_in_scope(admin, box, excluding_id=excluding_id)
    overlapping = sorted(
        zone.name
        for zone in nearby
        if check_geofences_intersect(
            latitude, longitude, radius_km, zone.latitude, zone.longitude, zone.radius_km
        )
    )
    if overlapping:
        shown = ", ".join(overlapping[:OVERLAP_NAMES_SHOWN])
        more = " and more" if len(overlapping) > OVERLAP_NAMES_SHOWN else ""
        raise ConflictError(
            f"The zone overlaps {shown}{more}. Move it or make it smaller.",
            details={"overlapping": overlapping[:OVERLAP_NAMES_SHOWN]},
        )


async def _get_in_scope(
    session: AsyncSession, admin: User, geofence_id: uuid.UUID, *, for_update: bool = False
) -> Geofence:
    geofence = await GeofenceRepository(session).find_in_scope(
        admin, geofence_id, for_update=for_update
    )
    if geofence is None:
        raise ResourceNotFoundError("Geofence", geofence_id)
    return geofence


async def list_geofences(
    session: AsyncSession, admin: User, page: PageParams
) -> PageResponse[GeofenceResponse]:
    repository = GeofenceRepository(session)
    zones, total = await repository.list_page(
        repository.select_in_scope(admin), offset=page.offset, limit=page.size
    )
    return build_page([to_geofence_response(zone) for zone in zones], total, page)


async def create_geofence(
    session: AsyncSession, admin: User, request: GeofenceCreateRequest
) -> GeofenceResponse:
    ward_id, taluka_id, district_id = await _place_for_new_zone(session, admin, request)
    repository = GeofenceRepository(session)
    await _raise_if_overlapping(
        repository, admin, request.latitude, request.longitude, request.radius_km
    )
    geofence = Geofence(
        id=uuid.uuid4(),
        name=request.name,
        latitude=request.latitude,
        longitude=request.longitude,
        radius_km=request.radius_km,
        created_by_id=admin.id,
        ward_id=ward_id,
        taluka_id=taluka_id,
        district_id=district_id,
    )
    session.add(geofence)
    await session.flush()
    await session.refresh(geofence, attribute_names=["created_at"])
    response = to_geofence_response(geofence, created_by_name=admin.name)
    await session.commit()
    logger.info(
        "Admin %s created geofence %s (ward %s, taluka %s, district %s)",
        admin.id,
        geofence.id,
        ward_id,
        taluka_id,
        district_id,
    )
    return response


async def update_geofence(
    session: AsyncSession, admin: User, geofence_id: uuid.UUID, request: GeofenceUpdateRequest
) -> GeofenceResponse:
    changes = request.model_dump(exclude_unset=True, exclude_none=True)
    if not changes:
        raise InvalidRequestError("No fields to update")
    geofence = await _get_in_scope(session, admin, geofence_id, for_update=True)
    if changes.keys() & {"latitude", "longitude", "radius_km"}:
        # Before, a move or resize skipped the overlap check that create runs. It runs
        # before the row changes, so a rejected move is never flushed.
        await _raise_if_overlapping(
            GeofenceRepository(session),
            admin,
            changes.get("latitude", geofence.latitude),
            changes.get("longitude", geofence.longitude),
            changes.get("radius_km", geofence.radius_km),
            excluding_id=geofence.id,
        )
    for field_name, value in changes.items():
        setattr(geofence, field_name, value)
    await session.flush()
    await session.refresh(geofence, attribute_names=["updated_at"])
    response = to_geofence_response(geofence)
    await session.commit()
    logger.info("Admin %s updated geofence %s (%s)", admin.id, geofence_id, sorted(changes))
    return response


async def delete_geofence(session: AsyncSession, admin: User, geofence_id: uuid.UUID) -> None:
    """Its broadcasts stay, unlinked from it."""
    geofence = await _get_in_scope(session, admin, geofence_id, for_update=True)
    await session.delete(geofence)
    await session.commit()
    logger.info("Admin %s deleted geofence %s", admin.id, geofence_id)


async def list_workers_in_geofence(
    session: AsyncSession, admin: User, geofence_id: uuid.UUID
) -> GeofenceWorkersResponse:
    """Workers in the admin's area whose last reported location is inside the zone.

    A worker's location is one point overwritten on each update, so each worker carries the
    age of that fix, and one with no fix or an old one is flagged stale.
    """
    geofence = await _get_in_scope(session, admin, geofence_id)
    candidates = await GeofenceRepository(session).list_workers_in_box(
        admin,
        bounding_box(geofence.latitude, geofence.longitude, geofence.radius_km),
        limit=MAX_WORKERS_LISTED,
    )
    now = now_utc()
    workers: list[GeofenceWorkerResponse] = []
    for worker in candidates:
        if worker.latitude is None or worker.longitude is None:
            continue
        distance_km = haversine_km(
            worker.latitude, worker.longitude, geofence.latitude, geofence.longitude
        )
        if distance_km > geofence.radius_km:
            continue
        age_minutes = (
            round((now - worker.location_updated_at).total_seconds() / 60, 1)
            if worker.location_updated_at
            else None
        )
        workers.append(
            GeofenceWorkerResponse(
                id=worker.id,
                name=worker.name,
                is_online=bool(worker.is_online),
                latitude=worker.latitude,
                longitude=worker.longitude,
                distance_km=round(distance_km, 2),
                location_updated_at=worker.location_updated_at,
                location_age_minutes=age_minutes,
                is_stale=age_minutes is None or age_minutes > STALE_AFTER_MINUTES,
            )
        )
    workers.sort(key=lambda worker: worker.distance_km)
    return GeofenceWorkersResponse(
        geofence=GeofenceSummary(
            id=geofence.id,
            name=geofence.name,
            latitude=geofence.latitude,
            longitude=geofence.longitude,
            radius_km=geofence.radius_km,
        ),
        total=len(workers),
        fresh=sum(1 for worker in workers if not worker.is_stale),
        stale_after_minutes=STALE_AFTER_MINUTES,
        workers=workers,
    )


async def list_alerts(
    session: AsyncSession, admin: User, geofence_id: uuid.UUID, page: PageParams
) -> PageResponse[GeofenceAlertResponse]:
    """Broadcasts to a zone, newest first. Recorded since migration b0c1d2e3f4 only."""
    geofence = await _get_in_scope(session, admin, geofence_id)
    repository = GeofenceRepository(session)
    alerts, total = await repository.list_page(
        repository.select_alerts(geofence.id), offset=page.offset, limit=page.size
    )
    return build_page([to_alert_response(alert) for alert in alerts], total, page)


async def send_alert(
    session: AsyncSession, admin: User, request: GeofenceAlertCreateRequest
) -> GeofenceAlertResponse:
    """Notify the people inside a saved zone or an ad-hoc circle, and record the broadcast."""
    sender_place = await _own_place(session, admin)
    zone: Optional[Geofence] = None
    if request.geofence_id is not None:
        zone = await _get_in_scope(session, admin, request.geofence_id)
        latitude, longitude, radius_km = zone.latitude, zone.longitude, zone.radius_km
    elif request.latitude is None or request.longitude is None or request.radius_km is None:
        raise InvalidRequestError("Supply geofence_id, or all of latitude, longitude and radius_km")
    else:
        latitude, longitude, radius_km = request.latitude, request.longitude, request.radius_km
    if radius_km > MAX_GEOFENCE_RADIUS_KM:
        raise InvalidRequestError(
            f"Radius {radius_km:g} km exceeds the {MAX_GEOFENCE_RADIUS_KM:g} km broadcast limit"
        )
    candidates = await GeofenceRepository(session).list_broadcast_candidates(
        admin,
        bounding_box(latitude, longitude, radius_km),
        limit=settings.GEOFENCE_NOTIFY_MAX_RECIPIENTS,
    )
    recipients = [
        person
        for person in candidates
        if person.latitude is not None
        and person.longitude is not None
        and haversine_km(latitude, longitude, person.latitude, person.longitude) <= radius_km
    ]
    pin_lat = request.location_lat if request.location_lat is not None else latitude
    pin_lng = request.location_lng if request.location_lng is not None else longitude
    if recipients:
        await session.execute(
            insert(Notification),
            [
                {
                    "id": uuid.uuid4(),
                    "user_id": person.id,
                    "title": request.title,
                    "body": request.body,
                    "type": SYSTEM_NOTIFICATION_TYPE,
                    "location_lat": pin_lat,
                    "location_lng": pin_lng,
                }
                for person in recipients
            ],
        )
        push_data = {"location_lat": str(pin_lat), "location_lng": str(pin_lng)}
        await session.execute(
            insert(OutboxMessage),
            [
                {
                    "kind": OutboxKind.PUSH,
                    "payload": {
                        "token": person.fcm_token,
                        "title": request.title,
                        "body": request.body,
                        "data": push_data,
                    },
                }
                for person in recipients
            ],
        )
    ward_id, taluka_id, district_id = sender_place
    alert = GeofenceAlert(
        id=uuid.uuid4(),
        geofence_id=zone.id if zone else None,
        latitude=latitude,
        longitude=longitude,
        radius_km=radius_km,
        title=request.title,
        body=request.body,
        sent_by_id=admin.id,
        recipients_notified=len(recipients),
        recipients_failed=0,
        ward_id=ward_id,
        taluka_id=taluka_id,
        district_id=district_id,
    )
    session.add(alert)
    await session.flush()
    await session.refresh(alert, attribute_names=["created_at"])
    response = to_alert_response(alert, sent_by_name=admin.name)
    await session.commit()
    logger.info(
        "Admin %s sent geofence alert %s (zone %s, %.1f km): %d recipient(s)",
        admin.id,
        alert.id,
        alert.geofence_id,
        radius_km,
        len(recipients),
    )
    return response

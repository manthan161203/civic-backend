"""The district → taluka → ward hierarchy: reads, admin edits, autocomplete and nearest ward.

Owns the transaction for every write. Scope rules: a super admin manages
everything, a district admin manages the talukas and wards of their district, and
a taluka admin manages the wards of their taluka. The route decides which roles
may call an endpoint at all; this module decides which rows they may touch.
"""

import uuid
from collections.abc import Sequence
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import LocationLevel, UserRole
from app.core.database import flush_or_conflict
from app.core.exceptions import (
    AuthorizationError,
    ConflictError,
    ResourceNotFoundError,
    ValidationError,
)
from app.core.logger import get_logger
from app.integrations.geocoding.places import Place
from app.models.location_model import District, Taluka, Ward
from app.models.user_model import User
from app.repositories.location_repository import (
    DistrictRepository,
    TalukaRepository,
    WardRepository,
)
from app.services.geocoding_service import geocode_place
from app.schemas.location_schemas import (
    DistrictCreateRequest,
    DistrictTreeResponse,
    DistrictUpdateRequest,
    LocationSuggestion,
    NearestWardResponse,
    TalukaCreateRequest,
    TalukaUpdateRequest,
    WardCreateRequest,
    WardUpdateRequest,
)
from app.utils.geo_math import bounding_box, haversine_km

logger = get_logger(__name__)

COUNTRY_NAME = "India"


# ── Reads ─────────────────────────────────────────────────────────────────────


async def list_districts(session: AsyncSession) -> Sequence[District]:
    return await DistrictRepository(session).list_all()


async def list_location_tree(session: AsyncSession) -> list[DistrictTreeResponse]:
    """Districts by name, their talukas by name, and each taluka's wards by number."""
    tree = [
        DistrictTreeResponse.model_validate(district)
        for district in await DistrictRepository(session).list_tree()
    ]
    for district in tree:
        district.talukas.sort(key=lambda taluka: taluka.name)
        for taluka in district.talukas:
            taluka.wards.sort(key=lambda ward: ward.ward_number)
    return tree


async def list_talukas(session: AsyncSession, district_id: uuid.UUID) -> Sequence[Taluka]:
    await get_district(session, district_id)
    return await TalukaRepository(session).list_in_district(district_id)


async def list_wards(session: AsyncSession, taluka_id: uuid.UUID) -> Sequence[Ward]:
    await get_taluka(session, taluka_id)
    return await WardRepository(session).list_in_taluka(taluka_id)


async def get_district(session: AsyncSession, district_id: uuid.UUID) -> District:
    district = await DistrictRepository(session).find_by_id(district_id)
    if district is None:
        raise ResourceNotFoundError("District", district_id)
    return district


async def get_taluka(session: AsyncSession, taluka_id: uuid.UUID) -> Taluka:
    taluka = await TalukaRepository(session).find_by_id(taluka_id)
    if taluka is None:
        raise ResourceNotFoundError("Taluka", taluka_id)
    return taluka


async def get_ward(session: AsyncSession, ward_id: uuid.UUID) -> Ward:
    ward = await WardRepository(session).find_by_id(ward_id)
    if ward is None:
        raise ResourceNotFoundError("Ward", ward_id)
    return ward


async def list_location_suggestions(
    session: AsyncSession,
    search_text: str,
    *,
    level: Optional[LocationLevel],
    district_id: Optional[uuid.UUID],
    taluka_id: Optional[uuid.UUID],
    limit: int,
) -> list[LocationSuggestion]:
    """Names containing ``search_text``, prefix matches first. ``level=None`` searches every level."""
    name_pattern = f"%{search_text}%"
    suggestions: list[LocationSuggestion] = []

    if level in (None, LocationLevel.DISTRICT):
        for district in await DistrictRepository(session).list_matching(name_pattern, limit):
            suggestions.append(
                LocationSuggestion(
                    type=LocationLevel.DISTRICT,
                    id=district.id,
                    name=district.name,
                    path=district.name,
                    centroid_lat=district.centroid_lat,
                    centroid_lon=district.centroid_lon,
                )
            )

    if level in (None, LocationLevel.TALUKA):
        for taluka, district in await TalukaRepository(session).list_matching(
            name_pattern, limit, district_id
        ):
            suggestions.append(
                LocationSuggestion(
                    type=LocationLevel.TALUKA,
                    id=taluka.id,
                    name=taluka.name,
                    path=f"{district.name} / {taluka.name}",
                    district_id=taluka.district_id,
                    centroid_lat=taluka.centroid_lat,
                    centroid_lon=taluka.centroid_lon,
                )
            )

    if level in (None, LocationLevel.WARD):
        for ward, taluka, district in await WardRepository(session).list_matching(
            name_pattern, limit, district_id, taluka_id
        ):
            suggestions.append(
                LocationSuggestion(
                    type=LocationLevel.WARD,
                    id=ward.id,
                    name=ward.name,
                    path=f"{district.name} / {taluka.name} / {ward.name}",
                    taluka_id=ward.taluka_id,
                    ward_number=ward.ward_number,
                    centroid_lat=ward.centroid_lat,
                    centroid_lon=ward.centroid_lon,
                )
            )

    lowered_search = search_text.lower()
    suggestions.sort(
        key=lambda suggestion: (
            not suggestion.name.lower().startswith(lowered_search),
            suggestion.name,
        )
    )
    return suggestions[:limit]


async def find_nearest_ward(
    session: AsyncSession, latitude: float, longitude: float, radius_km: float
) -> Optional[NearestWardResponse]:
    """The ward whose centroid is closest to the point, within ``radius_km``, or None."""
    candidates = await WardRepository(session).list_with_centroid_in(
        bounding_box(latitude, longitude, radius_km)
    )
    nearest: Optional[tuple[Ward, float]] = None
    for ward in candidates:
        # The bounding-box query only returns wards with a centroid.
        if ward.centroid_lat is None or ward.centroid_lon is None:
            continue
        distance_km = haversine_km(latitude, longitude, ward.centroid_lat, ward.centroid_lon)
        if distance_km <= radius_km and (nearest is None or distance_km < nearest[1]):
            nearest = (ward, distance_km)
    if nearest is None:
        return None
    ward, distance_km = nearest
    return NearestWardResponse(
        id=ward.id, name=ward.name, taluka_id=ward.taluka_id, distance_km=round(distance_km, 2)
    )


# ── Scope ─────────────────────────────────────────────────────────────────────


def _ensure_can_manage_district_contents(admin: User, district_id: uuid.UUID) -> None:
    """Talukas and wards inside ``district_id``: super admins, and that district's admin."""
    if admin.role == UserRole.ADMIN:
        return
    if admin.role == UserRole.DISTRICT_ADMIN and admin.district_id == district_id:
        return
    raise AuthorizationError("manage", "locations outside your district")


def _ensure_can_manage_wards_of(admin: User, taluka: Taluka) -> None:
    """Wards inside ``taluka``: super admins, its district's admin, and its own taluka admin."""
    if admin.role == UserRole.TALUKA_ADMIN:
        if admin.taluka_id == taluka.id:
            return
        raise AuthorizationError("manage", "wards outside your taluka")
    _ensure_can_manage_district_contents(admin, taluka.district_id)


# ── Geocoding ─────────────────────────────────────────────────────────────────


def _has_centroid(location: District | Taluka | Ward) -> bool:
    return location.centroid_lat is not None and location.centroid_lon is not None


def _apply_centroid(location: District | Taluka | Ward, coordinates: Optional[Place]) -> None:
    if coordinates is not None:
        location.centroid_lat = coordinates.latitude
        location.centroid_lon = coordinates.longitude


async def _geocode_ward(session: AsyncSession, ward: Ward) -> Optional[Place]:
    taluka = await get_taluka(session, ward.taluka_id)
    district = await get_district(session, taluka.district_id)
    return await geocode_outside_transaction(
        session, f"{ward.name}, {taluka.name}, {district.name}, {COUNTRY_NAME}"
    )


async def geocode_outside_transaction(session: AsyncSession, place: str) -> Optional[Place]:
    """Geocode ``place`` with no database transaction open.

    Nominatim can take seconds, and the request's read transaction would hold a pooled
    connection for all of it. Callers change nothing in the session before calling this,
    so the commit only ends the read transaction.
    """
    await session.commit()
    return await geocode_place(place)


def _will_have_centroid(location: District | Taluka | Ward, changes: dict) -> bool:
    return (
        changes.get("centroid_lat", location.centroid_lat) is not None
        and changes.get("centroid_lon", location.centroid_lon) is not None
    )


# ── Districts ─────────────────────────────────────────────────────────────────


async def create_district(session: AsyncSession, request: DistrictCreateRequest) -> District:
    repository = DistrictRepository(session)
    if await repository.find_by_name(request.name, request.state_name):
        raise ConflictError("District already exists")
    district = District(id=uuid.uuid4(), **request.model_dump())
    if not _has_centroid(district):
        _apply_centroid(
            district,
            await geocode_outside_transaction(
                session, f"{district.name}, {district.state_name}, {COUNTRY_NAME}"
            ),
        )
    session.add(district)
    # The unique key decides a race the "already exists?" check above cannot.
    await flush_or_conflict(session, "District already exists")
    await session.commit()
    logger.info("District created: %s (id=%s)", district.name, district.id)
    return district


async def update_district(
    session: AsyncSession, district_id: uuid.UUID, request: DistrictUpdateRequest
) -> District:
    district = await get_district(session, district_id)
    changes = request.model_dump(exclude_unset=True, exclude_none=True)
    new_name = changes.get("name", district.name)
    new_state_name = changes.get("state_name", district.state_name)
    if (new_name, new_state_name) != (district.name, district.state_name):
        if await DistrictRepository(session).find_by_name(new_name, new_state_name):
            raise ConflictError("District already exists")
    coordinates = None
    if not _will_have_centroid(district, changes):
        coordinates = await geocode_outside_transaction(
            session, f"{new_name}, {new_state_name}, {COUNTRY_NAME}"
        )
    for field_name, value in changes.items():
        setattr(district, field_name, value)
    _apply_centroid(district, coordinates)
    await flush_or_conflict(session, "District already exists")
    await session.commit()
    logger.info("District updated: %s (id=%s)", district.name, district.id)
    return district


async def delete_district(session: AsyncSession, district_id: uuid.UUID) -> None:
    await get_district(session, district_id)
    await DistrictRepository(session).delete_by_id(district_id)
    await session.commit()
    logger.info("District deleted: %s", district_id)


# ── Talukas ───────────────────────────────────────────────────────────────────


async def create_taluka(
    session: AsyncSession, admin: User, district_id: uuid.UUID, request: TalukaCreateRequest
) -> Taluka:
    _ensure_can_manage_district_contents(admin, district_id)
    district = await get_district(session, district_id)
    if await TalukaRepository(session).find_by_name(district_id, request.name):
        raise ConflictError("Taluka already exists in this district")
    taluka = Taluka(id=uuid.uuid4(), district_id=district_id, **request.model_dump())
    if not _has_centroid(taluka):
        _apply_centroid(
            taluka,
            await geocode_outside_transaction(
                session, f"{taluka.name}, {district.name}, {district.state_name}, {COUNTRY_NAME}"
            ),
        )
    session.add(taluka)
    await flush_or_conflict(session, "Taluka already exists in this district")
    await session.commit()
    logger.info("Taluka created: %s in district %s", taluka.name, district_id)
    return taluka


async def update_taluka(
    session: AsyncSession, admin: User, taluka_id: uuid.UUID, request: TalukaUpdateRequest
) -> Taluka:
    taluka = await get_taluka(session, taluka_id)
    _ensure_can_manage_district_contents(admin, taluka.district_id)
    changes = request.model_dump(exclude_unset=True, exclude_none=True)
    new_name = changes.get("name", taluka.name)
    if new_name != taluka.name and await TalukaRepository(session).find_by_name(
        taluka.district_id, new_name
    ):
        raise ConflictError("Taluka already exists in this district")
    coordinates = None
    if not _will_have_centroid(taluka, changes):
        district = await get_district(session, taluka.district_id)
        coordinates = await geocode_outside_transaction(
            session, f"{new_name}, {district.name}, {district.state_name}, {COUNTRY_NAME}"
        )
    for field_name, value in changes.items():
        setattr(taluka, field_name, value)
    _apply_centroid(taluka, coordinates)
    await flush_or_conflict(session, "Taluka already exists in this district")
    await session.commit()
    logger.info("Taluka updated: %s (id=%s)", taluka.name, taluka.id)
    return taluka


async def delete_taluka(session: AsyncSession, admin: User, taluka_id: uuid.UUID) -> None:
    taluka = await get_taluka(session, taluka_id)
    _ensure_can_manage_district_contents(admin, taluka.district_id)
    await TalukaRepository(session).delete_by_id(taluka_id)
    await session.commit()
    logger.info("Taluka deleted: %s", taluka_id)


# ── Wards ─────────────────────────────────────────────────────────────────────


async def create_ward(
    session: AsyncSession, admin: User, taluka_id: uuid.UUID, request: WardCreateRequest
) -> Ward:
    taluka = await get_taluka(session, taluka_id)
    _ensure_can_manage_wards_of(admin, taluka)
    if await WardRepository(session).find_by_number(taluka_id, request.ward_number):
        raise ConflictError("Ward number already exists in this taluka")
    ward = Ward(id=uuid.uuid4(), taluka_id=taluka_id, **request.model_dump())
    if not _has_centroid(ward):
        _apply_centroid(ward, await _geocode_ward(session, ward))
    session.add(ward)
    await flush_or_conflict(session, "Ward number already exists in this taluka")
    await session.commit()
    logger.info("Ward created: %s (#%s) in taluka %s", ward.name, ward.ward_number, taluka_id)
    return ward


async def update_ward(
    session: AsyncSession, admin: User, ward_id: uuid.UUID, request: WardUpdateRequest
) -> Ward:
    ward = await get_ward(session, ward_id)
    taluka = await get_taluka(session, ward.taluka_id)
    _ensure_can_manage_wards_of(admin, taluka)
    changes = request.model_dump(exclude_unset=True, exclude_none=True)
    new_ward_number = changes.get("ward_number", ward.ward_number)
    if new_ward_number != ward.ward_number and await WardRepository(session).find_by_number(
        ward.taluka_id, new_ward_number
    ):
        raise ConflictError("Ward number already exists in this taluka")
    coordinates = None
    if not _will_have_centroid(ward, changes):
        district = await get_district(session, taluka.district_id)
        new_name = changes.get("name", ward.name)
        coordinates = await geocode_outside_transaction(
            session, f"{new_name}, {taluka.name}, {district.name}, {COUNTRY_NAME}"
        )
    for field_name, value in changes.items():
        setattr(ward, field_name, value)
    _apply_centroid(ward, coordinates)
    await flush_or_conflict(session, "Ward number already exists in this taluka")
    await session.commit()
    logger.info("Ward updated: %s (id=%s)", ward.name, ward.id)
    return ward


async def delete_ward(session: AsyncSession, admin: User, ward_id: uuid.UUID) -> None:
    ward = await get_ward(session, ward_id)
    _ensure_can_manage_wards_of(admin, await get_taluka(session, ward.taluka_id))
    await WardRepository(session).delete_by_id(ward_id)
    await session.commit()
    logger.info("Ward deleted: %s", ward_id)


async def geocode_ward(session: AsyncSession, admin: User, ward_id: uuid.UUID) -> Ward:
    """Look the ward up by name and save its centroid; 422 when nothing matches."""
    ward = await get_ward(session, ward_id)
    _ensure_can_manage_wards_of(admin, await get_taluka(session, ward.taluka_id))
    coordinates = await _geocode_ward(session, ward)
    if coordinates is None:
        raise ValidationError("ward", "no coordinates were found for this ward name")
    _apply_centroid(ward, coordinates)
    await session.commit()
    logger.info("Geocoded ward %s: %s, %s", ward.name, ward.centroid_lat, ward.centroid_lon)
    return ward


async def resolve_place_in_admin_scope(
    session: AsyncSession, admin: User, level: str, place_id: uuid.UUID
) -> tuple[Optional[uuid.UUID], Optional[uuid.UUID], uuid.UUID]:
    """(ward, taluka, district) for a place an admin targets; 404 unknown, 403 outside their area.

    A ward fills in its taluka and district, a taluka its district. A ward counts as inside
    the area through the admin's own scope or a live override grant
    (``WardRepository.is_in_admin_scope``); a taluka only for its taluka or district admin,
    a district only for its district admin. The super admin may target any place.
    """
    is_super = admin.role == UserRole.ADMIN
    if level == LocationLevel.WARD:
        wards = WardRepository(session)
        place = await wards.find_place_ids(place_id)
        if place is None:
            raise ResourceNotFoundError("Ward", place_id)
        if not await wards.is_in_admin_scope(place_id, admin):
            raise AuthorizationError("target", "a ward outside your area")
        return place_id, place[0], place[1]
    if level == LocationLevel.TALUKA:
        taluka = await session.get(Taluka, place_id)
        if taluka is None:
            raise ResourceNotFoundError("Taluka", place_id)
        is_own = (admin.role == UserRole.TALUKA_ADMIN and admin.taluka_id == taluka.id) or (
            admin.role == UserRole.DISTRICT_ADMIN and admin.district_id == taluka.district_id
        )
        if not (is_super or is_own):
            raise AuthorizationError("target", "a taluka outside your area")
        return None, taluka.id, taluka.district_id
    district = await session.get(District, place_id)
    if district is None:
        raise ResourceNotFoundError("District", place_id)
    if not (
        is_super or (admin.role == UserRole.DISTRICT_ADMIN and admin.district_id == district.id)
    ):
        raise AuthorizationError("target", "a district outside your area")
    return None, None, district.id

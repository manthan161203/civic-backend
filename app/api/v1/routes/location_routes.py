"""``/api/v1/locations``: the district → taluka → ward hierarchy.

Reads are public (registration and reporting need them before sign-in). Writes
are for admins; the location service limits each admin to their own district or
taluka.
"""

import uuid
from typing import Any, Optional

from dataclasses import asdict

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import LocationLevel, UserRole
from app.constants.geo import NEAREST_WARD_RADIUS_KM
from app.core.database import get_async_session
from app.core.deps import get_current_user_async, require_role_async
from app.core.rate_limit import limiter
from app.models.user_model import User
from app.schemas.api_response_schemas import ApiResponse
from app.schemas.location_schemas import (
    GeocodedPlace,
    DistrictCreateRequest,
    DistrictResponse,
    DistrictTreeResponse,
    DistrictUpdateRequest,
    LocationSuggestion,
    NearestWardResponse,
    TalukaCreateRequest,
    TalukaResponse,
    TalukaUpdateRequest,
    WardCreateRequest,
    WardResponse,
    WardUpdateRequest,
)
from app.services import geocoding_service, location_service

router = APIRouter(prefix="/locations", tags=["Locations"])

require_super_admin = require_role_async(UserRole.ADMIN)
require_district_manager = require_role_async(UserRole.ADMIN, UserRole.DISTRICT_ADMIN)
require_ward_manager = require_role_async(
    UserRole.ADMIN, UserRole.DISTRICT_ADMIN, UserRole.TALUKA_ADMIN
)

NOT_FOUND: dict[int | str, dict[str, Any]] = {404: {"description": "The location does not exist"}}
FORBIDDEN: dict[int | str, dict[str, Any]] = {
    401: {"description": "Not signed in"},
    403: {"description": "The role or the admin's scope does not allow this"},
}
CONFLICT: dict[int | str, dict[str, Any]] = {
    409: {"description": "A location with that name or number already exists"}
}
INVALID: dict[int | str, dict[str, Any]] = {422: {"description": "The request is invalid"}}


# ── Public reads ──────────────────────────────────────────────────────────────


@router.get(
    "/tree",
    response_model=ApiResponse[list[DistrictTreeResponse]],
    summary="Every district with its talukas and wards, for cascading pickers",
)
async def get_location_tree(
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[list[DistrictTreeResponse]]:
    tree = await location_service.list_location_tree(session)
    return ApiResponse(data=tree)


GEOCODE_RATE_LIMIT = "30/minute"
GEOCODE_ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"description": "Not signed in"},
    422: {"description": "The query is too short or the coordinates are out of range"},
    429: {"description": "Too many lookups this minute"},
    503: {"description": "The address provider is unavailable or busy"},
}


@router.get(
    "/geocode",
    response_model=ApiResponse[list[GeocodedPlace]],
    summary="Places matching an address, best first; call on submit, not on every keystroke",
    responses=GEOCODE_ERRORS,
)
@limiter.limit(GEOCODE_RATE_LIMIT)
async def geocode_address(
    request: Request,
    query: str = Query(..., alias="q", min_length=1, max_length=200),
    limit: int = Query(
        geocoding_service.MAX_SEARCH_RESULTS, ge=1, le=geocoding_service.MAX_SEARCH_RESULTS
    ),
    _current_user: User = Depends(get_current_user_async),
) -> ApiResponse[list[GeocodedPlace]]:
    places = await geocoding_service.search_places(query, limit)
    return ApiResponse(data=[GeocodedPlace(**asdict(place)) for place in places])


@router.get(
    "/reverse-geocode",
    response_model=ApiResponse[Optional[GeocodedPlace]],
    summary="The address at a point, or null when none is known",
    responses=GEOCODE_ERRORS,
)
@limiter.limit(GEOCODE_RATE_LIMIT)
async def reverse_geocode_point(
    request: Request,
    latitude: float = Query(..., ge=-90, le=90),
    longitude: float = Query(..., ge=-180, le=180),
    _current_user: User = Depends(get_current_user_async),
) -> ApiResponse[Optional[GeocodedPlace]]:
    place = await geocoding_service.reverse_geocode(latitude, longitude)
    return ApiResponse(data=GeocodedPlace(**asdict(place)) if place else None)


@router.get(
    "/suggest",
    response_model=ApiResponse[list[LocationSuggestion]],
    summary="Autocomplete location names, prefix matches first",
    responses=INVALID,
)
async def suggest_locations(
    search_text: str = Query(..., alias="q", min_length=1, max_length=100),
    level: Optional[LocationLevel] = Query(None, description="Search one level; omit for all"),
    district_id: Optional[uuid.UUID] = Query(None, description="Only talukas and wards in it"),
    taluka_id: Optional[uuid.UUID] = Query(None, description="Only wards in it"),
    limit: int = Query(8, ge=1, le=20),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[list[LocationSuggestion]]:
    suggestions = await location_service.list_location_suggestions(
        session,
        search_text,
        level=level,
        district_id=district_id,
        taluka_id=taluka_id,
        limit=limit,
    )
    return ApiResponse(data=suggestions)


@router.get(
    "/nearby-ward",
    response_model=ApiResponse[Optional[NearestWardResponse]],
    summary="The ward nearest to a point, or null when none is within the radius",
    responses=INVALID,
)
async def get_nearest_ward(
    latitude: float = Query(..., ge=-90, le=90),
    longitude: float = Query(..., ge=-180, le=180),
    radius_km: float = Query(NEAREST_WARD_RADIUS_KM, ge=1, le=50),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[Optional[NearestWardResponse]]:
    nearest_ward = await location_service.find_nearest_ward(session, latitude, longitude, radius_km)
    return ApiResponse(data=nearest_ward)


@router.get(
    "/districts",
    response_model=ApiResponse[list[DistrictResponse]],
    summary="Every district",
)
async def list_districts(
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[list[DistrictResponse]]:
    districts = await location_service.list_districts(session)
    return ApiResponse(data=[DistrictResponse.model_validate(district) for district in districts])


@router.get(
    "/districts/{district_id}/talukas",
    response_model=ApiResponse[list[TalukaResponse]],
    summary="The talukas of one district",
    responses=NOT_FOUND,
)
async def list_talukas(
    district_id: uuid.UUID, session: AsyncSession = Depends(get_async_session)
) -> ApiResponse[list[TalukaResponse]]:
    talukas = await location_service.list_talukas(session, district_id)
    return ApiResponse(data=[TalukaResponse.model_validate(taluka) for taluka in talukas])


@router.get(
    "/talukas/{taluka_id}/wards",
    response_model=ApiResponse[list[WardResponse]],
    summary="The wards of one taluka, by ward number",
    responses=NOT_FOUND,
)
async def list_wards(
    taluka_id: uuid.UUID, session: AsyncSession = Depends(get_async_session)
) -> ApiResponse[list[WardResponse]]:
    wards = await location_service.list_wards(session, taluka_id)
    return ApiResponse(data=[WardResponse.model_validate(ward) for ward in wards])


# ── Districts (super admin) ───────────────────────────────────────────────────


@router.post(
    "/districts",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[DistrictResponse],
    summary="Create a district; the centroid is geocoded when not given",
    responses={**FORBIDDEN, **CONFLICT, **INVALID},
)
async def create_district(
    request: DistrictCreateRequest,
    _admin: User = Depends(require_super_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[DistrictResponse]:
    district = await location_service.create_district(session, request)
    return ApiResponse(data=DistrictResponse.model_validate(district), message="District created")


@router.patch(
    "/districts/{district_id}",
    response_model=ApiResponse[DistrictResponse],
    summary="Update a district",
    responses={**FORBIDDEN, **NOT_FOUND, **CONFLICT, **INVALID},
)
async def update_district(
    district_id: uuid.UUID,
    request: DistrictUpdateRequest,
    _admin: User = Depends(require_super_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[DistrictResponse]:
    district = await location_service.update_district(session, district_id, request)
    return ApiResponse(data=DistrictResponse.model_validate(district), message="District updated")


@router.delete(
    "/districts/{district_id}",
    response_model=ApiResponse[None],
    summary="Delete a district with all its talukas and wards",
    responses={**FORBIDDEN, **NOT_FOUND},
)
async def delete_district(
    district_id: uuid.UUID,
    _admin: User = Depends(require_super_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[None]:
    await location_service.delete_district(session, district_id)
    return ApiResponse(message="District deleted")


# ── Talukas (district admin and above) ────────────────────────────────────────


@router.post(
    "/districts/{district_id}/talukas",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[TalukaResponse],
    summary="Create a taluka in a district; the centroid is geocoded when not given",
    responses={**FORBIDDEN, **NOT_FOUND, **CONFLICT, **INVALID},
)
async def create_taluka(
    district_id: uuid.UUID,
    request: TalukaCreateRequest,
    admin: User = Depends(require_district_manager),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[TalukaResponse]:
    taluka = await location_service.create_taluka(session, admin, district_id, request)
    return ApiResponse(data=TalukaResponse.model_validate(taluka), message="Taluka created")


@router.patch(
    "/talukas/{taluka_id}",
    response_model=ApiResponse[TalukaResponse],
    summary="Update a taluka",
    responses={**FORBIDDEN, **NOT_FOUND, **CONFLICT, **INVALID},
)
async def update_taluka(
    taluka_id: uuid.UUID,
    request: TalukaUpdateRequest,
    admin: User = Depends(require_district_manager),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[TalukaResponse]:
    taluka = await location_service.update_taluka(session, admin, taluka_id, request)
    return ApiResponse(data=TalukaResponse.model_validate(taluka), message="Taluka updated")


@router.delete(
    "/talukas/{taluka_id}",
    response_model=ApiResponse[None],
    summary="Delete a taluka with all its wards",
    responses={**FORBIDDEN, **NOT_FOUND},
)
async def delete_taluka(
    taluka_id: uuid.UUID,
    admin: User = Depends(require_district_manager),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[None]:
    await location_service.delete_taluka(session, admin, taluka_id)
    return ApiResponse(message="Taluka deleted")


# ── Wards (taluka admin and above) ────────────────────────────────────────────


@router.post(
    "/talukas/{taluka_id}/wards",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[WardResponse],
    summary="Create a ward in a taluka; the centroid is geocoded when not given",
    responses={**FORBIDDEN, **NOT_FOUND, **CONFLICT, **INVALID},
)
async def create_ward(
    taluka_id: uuid.UUID,
    request: WardCreateRequest,
    admin: User = Depends(require_ward_manager),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[WardResponse]:
    ward = await location_service.create_ward(session, admin, taluka_id, request)
    return ApiResponse(data=WardResponse.model_validate(ward), message="Ward created")


@router.patch(
    "/wards/{ward_id}",
    response_model=ApiResponse[WardResponse],
    summary="Update a ward",
    responses={**FORBIDDEN, **NOT_FOUND, **CONFLICT, **INVALID},
)
async def update_ward(
    ward_id: uuid.UUID,
    request: WardUpdateRequest,
    admin: User = Depends(require_ward_manager),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[WardResponse]:
    ward = await location_service.update_ward(session, admin, ward_id, request)
    return ApiResponse(data=WardResponse.model_validate(ward), message="Ward updated")


@router.delete(
    "/wards/{ward_id}",
    response_model=ApiResponse[None],
    summary="Delete a ward",
    responses={**FORBIDDEN, **NOT_FOUND},
)
async def delete_ward(
    ward_id: uuid.UUID,
    admin: User = Depends(require_ward_manager),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[None]:
    await location_service.delete_ward(session, admin, ward_id)
    return ApiResponse(message="Ward deleted")


@router.post(
    "/wards/{ward_id}/geocode",
    response_model=ApiResponse[WardResponse],
    summary="Look up and save a ward's centroid from its name",
    responses={**FORBIDDEN, **NOT_FOUND, 422: {"description": "No coordinates match the name"}},
)
async def geocode_ward(
    ward_id: uuid.UUID,
    admin: User = Depends(require_ward_manager),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[WardResponse]:
    ward = await location_service.geocode_ward(session, admin, ward_id)
    return ApiResponse(data=WardResponse.model_validate(ward), message="Ward geocoded")

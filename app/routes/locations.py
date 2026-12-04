"""Legacy ``/locations`` paths: thin adapters over ``app/services/location_service.py``.

They keep the old contract (query-string parameters, bare JSON bodies, 204 on
delete) for app builds that predate ``/api/v1/locations``, and go away in roadmap
P6. New code calls ``/api/v1/locations``.
"""

import uuid
from typing import Any, Optional

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.routes.location_routes import (
    require_district_manager,
    require_super_admin,
    require_ward_manager,
)
from app.constants.enums import LocationLevel
from app.core.database import get_async_session
from app.models.user_model import User
from app.schemas.location_schemas import (
    DEFAULT_STATE_NAME,
    DistrictCreateRequest,
    DistrictResponse,
    DistrictUpdateRequest,
    TalukaCreateRequest,
    TalukaResponse,
    TalukaUpdateRequest,
    WardCreateRequest,
    WardResponse,
    WardUpdateRequest,
)
from app.services import location_service

router = APIRouter(prefix="/locations", tags=["Locations (legacy)"])

ALL_LEVELS = "all"


def _as_json(model: Any) -> Any:
    return model.model_dump(mode="json")


@router.get("/suggest", summary="Legacy: use GET /api/v1/locations/suggest")
async def suggest_locations(
    q: str = Query(..., min_length=1, max_length=100),
    type: str = Query(ALL_LEVELS, description="district | taluka | ward | all"),
    district_id: Optional[uuid.UUID] = Query(None),
    taluka_id: Optional[uuid.UUID] = Query(None),
    limit: int = Query(8, ge=1, le=20),
    session: AsyncSession = Depends(get_async_session),
) -> list[dict]:
    if type != ALL_LEVELS and type not in {level.value for level in LocationLevel}:
        return []
    suggestions = await location_service.list_location_suggestions(
        session,
        q,
        level=None if type == ALL_LEVELS else LocationLevel(type),
        district_id=district_id,
        taluka_id=taluka_id,
        limit=limit,
    )
    return [_as_json(suggestion) for suggestion in suggestions]


@router.get("/districts", summary="Legacy: use GET /api/v1/locations/districts")
async def list_districts(session: AsyncSession = Depends(get_async_session)) -> list[dict]:
    districts = await location_service.list_districts(session)
    return [_as_json(DistrictResponse.model_validate(district)) for district in districts]


@router.post(
    "/districts",
    status_code=status.HTTP_201_CREATED,
    summary="Legacy: use POST /api/v1/locations/districts",
)
async def create_district(
    name: str = Query(..., min_length=1, max_length=100),
    state_name: str = Query(DEFAULT_STATE_NAME, min_length=1, max_length=100),
    centroid_lat: Optional[float] = Query(None, ge=-90, le=90),
    centroid_lon: Optional[float] = Query(None, ge=-180, le=180),
    _admin: User = Depends(require_super_admin),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    request = DistrictCreateRequest(
        name=name, state_name=state_name, centroid_lat=centroid_lat, centroid_lon=centroid_lon
    )
    district = await location_service.create_district(session, request)
    return _as_json(DistrictResponse.model_validate(district))


@router.delete(
    "/districts/{district_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Legacy: use DELETE /api/v1/locations/districts/{district_id}",
)
async def delete_district(
    district_id: uuid.UUID,
    _admin: User = Depends(require_super_admin),
    session: AsyncSession = Depends(get_async_session),
) -> None:
    await location_service.delete_district(session, district_id)


@router.patch(
    "/districts/{district_id}",
    summary="Legacy: use PATCH /api/v1/locations/districts/{district_id}",
)
async def update_district(
    district_id: uuid.UUID,
    name: str = Query(..., min_length=1, max_length=100),
    state_name: Optional[str] = Query(None, min_length=1, max_length=100),
    centroid_lat: Optional[float] = Query(None, ge=-90, le=90),
    centroid_lon: Optional[float] = Query(None, ge=-180, le=180),
    _admin: User = Depends(require_super_admin),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    request = DistrictUpdateRequest(
        name=name, state_name=state_name, centroid_lat=centroid_lat, centroid_lon=centroid_lon
    )
    district = await location_service.update_district(session, district_id, request)
    return _as_json(DistrictResponse.model_validate(district))


@router.get(
    "/districts/{district_id}/talukas",
    summary="Legacy: use GET /api/v1/locations/districts/{district_id}/talukas",
)
async def list_talukas(
    district_id: uuid.UUID, session: AsyncSession = Depends(get_async_session)
) -> list[dict]:
    talukas = await location_service.list_talukas(session, district_id)
    return [_as_json(TalukaResponse.model_validate(taluka)) for taluka in talukas]


@router.post(
    "/districts/{district_id}/talukas",
    status_code=status.HTTP_201_CREATED,
    summary="Legacy: use POST /api/v1/locations/districts/{district_id}/talukas",
)
async def create_taluka(
    district_id: uuid.UUID,
    name: str = Query(..., min_length=1, max_length=100),
    centroid_lat: Optional[float] = Query(None, ge=-90, le=90),
    centroid_lon: Optional[float] = Query(None, ge=-180, le=180),
    admin: User = Depends(require_district_manager),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    request = TalukaCreateRequest(name=name, centroid_lat=centroid_lat, centroid_lon=centroid_lon)
    taluka = await location_service.create_taluka(session, admin, district_id, request)
    return _as_json(TalukaResponse.model_validate(taluka))


@router.delete(
    "/talukas/{taluka_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Legacy: use DELETE /api/v1/locations/talukas/{taluka_id}",
)
async def delete_taluka(
    taluka_id: uuid.UUID,
    admin: User = Depends(require_district_manager),
    session: AsyncSession = Depends(get_async_session),
) -> None:
    await location_service.delete_taluka(session, admin, taluka_id)


@router.patch(
    "/talukas/{taluka_id}", summary="Legacy: use PATCH /api/v1/locations/talukas/{taluka_id}"
)
async def update_taluka(
    taluka_id: uuid.UUID,
    name: str = Query(..., min_length=1, max_length=100),
    centroid_lat: Optional[float] = Query(None, ge=-90, le=90),
    centroid_lon: Optional[float] = Query(None, ge=-180, le=180),
    admin: User = Depends(require_district_manager),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    request = TalukaUpdateRequest(name=name, centroid_lat=centroid_lat, centroid_lon=centroid_lon)
    taluka = await location_service.update_taluka(session, admin, taluka_id, request)
    return _as_json(TalukaResponse.model_validate(taluka))


@router.get(
    "/talukas/{taluka_id}/wards",
    summary="Legacy: use GET /api/v1/locations/talukas/{taluka_id}/wards",
)
async def list_wards(
    taluka_id: uuid.UUID, session: AsyncSession = Depends(get_async_session)
) -> list[dict]:
    wards = await location_service.list_wards(session, taluka_id)
    return [_as_json(WardResponse.model_validate(ward)) for ward in wards]


@router.post(
    "/talukas/{taluka_id}/wards",
    status_code=status.HTTP_201_CREATED,
    summary="Legacy: use POST /api/v1/locations/talukas/{taluka_id}/wards",
)
async def create_ward(
    taluka_id: uuid.UUID,
    name: str = Query(..., min_length=1, max_length=100),
    ward_number: int = Query(..., ge=1),
    centroid_lat: Optional[float] = Query(None, ge=-90, le=90),
    centroid_lon: Optional[float] = Query(None, ge=-180, le=180),
    admin: User = Depends(require_ward_manager),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    request = WardCreateRequest(
        name=name, ward_number=ward_number, centroid_lat=centroid_lat, centroid_lon=centroid_lon
    )
    ward = await location_service.create_ward(session, admin, taluka_id, request)
    return _as_json(WardResponse.model_validate(ward))


@router.delete(
    "/wards/{ward_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Legacy: use DELETE /api/v1/locations/wards/{ward_id}",
)
async def delete_ward(
    ward_id: uuid.UUID,
    admin: User = Depends(require_ward_manager),
    session: AsyncSession = Depends(get_async_session),
) -> None:
    await location_service.delete_ward(session, admin, ward_id)


@router.patch("/wards/{ward_id}", summary="Legacy: use PATCH /api/v1/locations/wards/{ward_id}")
async def update_ward(
    ward_id: uuid.UUID,
    name: str = Query(..., min_length=1, max_length=100),
    ward_number: Optional[int] = Query(None, ge=1),
    centroid_lat: Optional[float] = Query(None, ge=-90, le=90),
    centroid_lon: Optional[float] = Query(None, ge=-180, le=180),
    admin: User = Depends(require_ward_manager),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    request = WardUpdateRequest(
        name=name, ward_number=ward_number, centroid_lat=centroid_lat, centroid_lon=centroid_lon
    )
    ward = await location_service.update_ward(session, admin, ward_id, request)
    return _as_json(WardResponse.model_validate(ward))


@router.post(
    "/wards/{ward_id}/geocode",
    summary="Legacy: use POST /api/v1/locations/wards/{ward_id}/geocode",
)
async def geocode_ward(
    ward_id: uuid.UUID,
    admin: User = Depends(require_ward_manager),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    ward = await location_service.geocode_ward(session, admin, ward_id)
    return _as_json(WardResponse.model_validate(ward))


@router.get("/tree", summary="Legacy: use GET /api/v1/locations/tree")
async def get_full_tree(session: AsyncSession = Depends(get_async_session)) -> list[dict]:
    return [_as_json(district) for district in await location_service.list_location_tree(session)]


@router.get("/nearby-ward", summary="Legacy: use GET /api/v1/locations/nearby-ward")
async def get_nearby_ward(
    latitude: float = Query(...),
    longitude: float = Query(...),
    radius_km: float = Query(10, ge=1, le=50),
    session: AsyncSession = Depends(get_async_session),
) -> Optional[dict]:
    nearest_ward = await location_service.find_nearest_ward(session, latitude, longitude, radius_km)
    return _as_json(nearest_ward) if nearest_ward else None

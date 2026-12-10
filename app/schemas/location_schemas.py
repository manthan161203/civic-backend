"""Request and response models for the district → taluka → ward hierarchy."""

import uuid
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, computed_field

from app.constants.enums import LocationLevel

DEFAULT_STATE_NAME = "Gujarat"


def _latitude_field():
    return Field(default=None, ge=-90, le=90)


def _longitude_field():
    return Field(default=None, ge=-180, le=180)


class _LocationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    centroid_lat: Optional[float]
    centroid_lon: Optional[float]

    @computed_field  # type: ignore[prop-decorator]
    @property
    def geocoded(self) -> bool:
        """True when the centroid is set, so distance-based routing works here."""
        return self.centroid_lat is not None and self.centroid_lon is not None


class DistrictResponse(_LocationResponse):
    state_name: str


class TalukaResponse(_LocationResponse):
    district_id: uuid.UUID


class WardResponse(_LocationResponse):
    ward_number: int
    taluka_id: uuid.UUID


class TalukaTreeResponse(TalukaResponse):
    wards: list[WardResponse]


class DistrictTreeResponse(DistrictResponse):
    talukas: list[TalukaTreeResponse]


class LocationSuggestion(BaseModel):
    """One autocomplete match, with its full path for display ("Rajkot / Rajkot / Ward 1")."""

    type: LocationLevel
    id: uuid.UUID
    name: str
    path: str
    centroid_lat: Optional[float] = None
    centroid_lon: Optional[float] = None
    district_id: Optional[uuid.UUID] = None
    taluka_id: Optional[uuid.UUID] = None
    ward_number: Optional[int] = None


class NearestWardResponse(BaseModel):
    id: uuid.UUID
    name: str
    taluka_id: uuid.UUID
    distance_km: float


class DistrictCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    state_name: str = Field(default=DEFAULT_STATE_NAME, min_length=1, max_length=100)
    centroid_lat: Optional[float] = _latitude_field()
    centroid_lon: Optional[float] = _longitude_field()


class DistrictUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    state_name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    centroid_lat: Optional[float] = _latitude_field()
    centroid_lon: Optional[float] = _longitude_field()


class TalukaCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    centroid_lat: Optional[float] = _latitude_field()
    centroid_lon: Optional[float] = _longitude_field()


class TalukaUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    centroid_lat: Optional[float] = _latitude_field()
    centroid_lon: Optional[float] = _longitude_field()


class WardCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    ward_number: int = Field(ge=1)
    centroid_lat: Optional[float] = _latitude_field()
    centroid_lon: Optional[float] = _longitude_field()


class WardUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    ward_number: Optional[int] = Field(default=None, ge=1)
    centroid_lat: Optional[float] = _latitude_field()
    centroid_lon: Optional[float] = _longitude_field()


class GeocodedPlace(BaseModel):
    """An address and its coordinates, from the geocoding provider."""

    display_name: str
    latitude: float
    longitude: float
    street: Optional[str] = None
    locality: Optional[str] = None
    district: Optional[str] = None
    state: Optional[str] = None

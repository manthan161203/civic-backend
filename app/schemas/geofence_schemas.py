"""Geofences (circular zones admins draw) and the broadcasts sent to people inside them."""

import uuid
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.services.geofence_utils import MAX_GEOFENCE_RADIUS_KM

MIN_GEOFENCE_RADIUS_KM = 0.1
GEOFENCE_NAME_MAX_LENGTH = 255
ALERT_TITLE_MAX_LENGTH = 200
ALERT_BODY_MAX_LENGTH = 1000


def _strip_name(name: Optional[str]) -> Optional[str]:
    if name is None:
        return None
    if not name.strip():
        raise ValueError("name cannot be empty or whitespace")
    return name.strip()


class GeofenceCreateRequest(BaseModel):
    """A new zone. Only the super admin chooses its place; anyone else gets their own area."""

    name: str = Field(min_length=1, max_length=GEOFENCE_NAME_MAX_LENGTH)
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    radius_km: float = Field(ge=MIN_GEOFENCE_RADIUS_KM, le=MAX_GEOFENCE_RADIUS_KM)
    ward_id: Optional[uuid.UUID] = Field(default=None, description="Super admin only")
    taluka_id: Optional[uuid.UUID] = Field(default=None, description="Super admin only")
    district_id: Optional[uuid.UUID] = Field(default=None, description="Super admin only")

    _name = field_validator("name")(_strip_name)


class GeofenceUpdateRequest(BaseModel):
    """Name, centre or radius; the place a zone belongs to is not editable."""

    name: Optional[str] = Field(default=None, min_length=1, max_length=GEOFENCE_NAME_MAX_LENGTH)
    latitude: Optional[float] = Field(default=None, ge=-90, le=90)
    longitude: Optional[float] = Field(default=None, ge=-180, le=180)
    radius_km: Optional[float] = Field(
        default=None, ge=MIN_GEOFENCE_RADIUS_KM, le=MAX_GEOFENCE_RADIUS_KM
    )

    _name = field_validator("name")(_strip_name)


class GeofenceResponse(BaseModel):
    """A zone. Ward, taluka and district all null means a state-level zone."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    latitude: float
    longitude: float
    radius_km: float
    created_by_name: Optional[str] = None
    created_at: datetime
    ward_id: Optional[uuid.UUID] = None
    taluka_id: Optional[uuid.UUID] = None
    district_id: Optional[uuid.UUID] = None


class GeofenceSummary(BaseModel):
    id: uuid.UUID
    name: str
    latitude: float
    longitude: float
    radius_km: float


class GeofenceWorkerResponse(BaseModel):
    """A worker whose last reported location is inside the zone."""

    id: uuid.UUID
    name: Optional[str] = None
    is_online: bool
    latitude: float
    longitude: float
    distance_km: float
    location_updated_at: Optional[datetime] = None
    location_age_minutes: Optional[float] = None
    is_stale: bool = Field(description="No location fix, or one older than stale_after_minutes")


class GeofenceWorkersResponse(BaseModel):
    geofence: GeofenceSummary
    total: int
    fresh: int
    stale_after_minutes: int
    workers: list[GeofenceWorkerResponse]


class GeofenceAlertCreateRequest(BaseModel):
    """A broadcast to a saved zone (``geofence_id``) or to an ad-hoc circle, not both."""

    title: str = Field(min_length=1, max_length=ALERT_TITLE_MAX_LENGTH)
    body: str = Field(min_length=1, max_length=ALERT_BODY_MAX_LENGTH)
    geofence_id: Optional[uuid.UUID] = None
    latitude: Optional[float] = Field(default=None, ge=-90, le=90)
    longitude: Optional[float] = Field(default=None, ge=-180, le=180)
    radius_km: Optional[float] = Field(default=None, gt=0, le=MAX_GEOFENCE_RADIUS_KM)
    location_lat: Optional[float] = Field(
        default=None, ge=-90, le=90, description="Map pin in the notification; the centre if unset"
    )
    location_lng: Optional[float] = Field(default=None, ge=-180, le=180)

    @model_validator(mode="after")
    def _zone_or_circle(self) -> "GeofenceAlertCreateRequest":
        circle = (self.latitude, self.longitude, self.radius_km)
        if self.geofence_id is not None:
            if any(value is not None for value in circle):
                raise ValueError("Supply either geofence_id or latitude/longitude/radius_km")
        elif any(value is None for value in circle):
            raise ValueError("Supply geofence_id, or all of latitude, longitude and radius_km")
        return self


class GeofenceAlertResponse(BaseModel):
    """One broadcast. The push is queued in the same transaction and sent by the jobs process."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    geofence_id: Optional[uuid.UUID] = None
    title: str
    body: str
    latitude: float
    longitude: float
    radius_km: float
    recipients_notified: int = Field(description="People a notification was queued for")
    recipients_failed: int
    sent_by_id: Optional[uuid.UUID] = None
    sent_by_name: Optional[str] = None
    created_at: datetime

"""Announcements as their authors and admins manage them."""

import uuid
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

AnnouncementScope = Literal["ward", "taluka", "district", "state"]


class AnnouncementCreateRequest(BaseModel):
    """The place matching the scope is required (none for state) and must lie in your area;
    the places above it are filled in. Only the super admin posts state-wide."""

    title: str = Field(..., min_length=1, max_length=200)
    body: str = Field(..., min_length=1, max_length=5000)
    scope: AnnouncementScope
    ward_id: Optional[uuid.UUID] = None
    taluka_id: Optional[uuid.UUID] = None
    district_id: Optional[uuid.UUID] = None
    expires_at: Optional[datetime] = None
    location_lat: Optional[float] = Field(None, ge=-90, le=90)
    location_lng: Optional[float] = Field(None, ge=-180, le=180)


class AnnouncementUpdateRequest(BaseModel):
    """Text, expiry and map pin only. Re-scoping is a delete and a new post; an explicit null
    clears the expiry or the pin. Editing never notifies anyone again."""

    title: Optional[str] = Field(None, min_length=1, max_length=200)
    body: Optional[str] = Field(None, min_length=1, max_length=5000)
    expires_at: Optional[datetime] = None
    location_lat: Optional[float] = Field(None, ge=-90, le=90)
    location_lng: Optional[float] = Field(None, ge=-180, le=180)


class AdminAnnouncementResponse(BaseModel):
    id: uuid.UUID
    title: str
    body: str
    scope: str
    ward_id: Optional[uuid.UUID] = None
    taluka_id: Optional[uuid.UUID] = None
    district_id: Optional[uuid.UUID] = None
    expires_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime
    push_dispatched_at: Optional[datetime] = Field(
        None, description="Set once the push went out; an edit after it reaches no one again"
    )
    author_id: uuid.UUID
    location_lat: Optional[float] = None
    location_lng: Optional[float] = None

    model_config = {"from_attributes": True}

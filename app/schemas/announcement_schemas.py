"""Announcements as their readers see them."""

import uuid
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field


class AnnouncementResponse(BaseModel):
    id: uuid.UUID
    title: str
    body: str
    scope: str = Field(..., description="ward | taluka | district | state")
    ward_id: Optional[uuid.UUID] = None
    ward_name: Optional[str] = None
    taluka_id: Optional[uuid.UUID] = None
    district_id: Optional[uuid.UUID] = None
    location_lat: Optional[float] = None
    location_lng: Optional[float] = None
    expires_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime

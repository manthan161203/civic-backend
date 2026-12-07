"""The signed-in user's in-app notifications."""

import uuid
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field


class NotificationResponse(BaseModel):
    id: uuid.UUID
    issue_id: Optional[uuid.UUID] = None
    title: str
    body: str
    type: str = Field(..., description="status_update | assignment | resolution | system")
    is_read: bool
    action_type: Optional[str] = Field(None, description="What the app opens on a tap")
    location_lat: Optional[float] = None
    location_lng: Optional[float] = None
    created_at: datetime

    model_config = {"from_attributes": True}


class NotificationCountResponse(BaseModel):
    unread: int
    total: int


class NotificationsChangedResponse(BaseModel):
    """How many notifications a bulk action marked read or deleted."""

    count: int

"""Wards a citizen follows, to hear about new issues there."""

import uuid
from datetime import datetime
from typing import Optional

from pydantic import BaseModel


class WardSubscriptionResponse(BaseModel):
    ward_id: uuid.UUID
    ward_name: Optional[str] = None
    ward_number: Optional[int] = None
    subscribed_at: datetime

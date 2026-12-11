"""Issue types citizens typed under "other", counted so the common ones can be approved."""

import uuid
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field


class CustomIssueTypeResponse(BaseModel):
    id: uuid.UUID
    label: str
    slug: str
    usage_count: int
    is_approved: bool
    suggested_by: Optional[uuid.UUID] = None
    created_at: datetime

    model_config = {"from_attributes": True}


class CustomIssueTypeRenameRequest(BaseModel):
    """A new label for a custom issue type; its slug follows the label."""

    label: str = Field(..., min_length=1, max_length=100)

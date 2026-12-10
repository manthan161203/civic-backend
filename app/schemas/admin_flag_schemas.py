"""Moderation: reports citizens made about issues and comments in an admin's area."""

import uuid
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.constants.enums import FlagReason, FlagStatus


class AdminFlagResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    reporter_id: Optional[uuid.UUID] = Field(default=None, description="None for an AI flag")
    source: Literal["citizen", "ai"] = Field(
        description="Who raised it: a citizen or AI moderation"
    )
    issue_id: uuid.UUID
    comment_id: Optional[uuid.UUID] = None
    reason: FlagReason
    details: Optional[str] = None
    status: FlagStatus
    created_at: datetime


class FlagReviewRequest(BaseModel):
    status: Literal["reviewed", "dismissed"]

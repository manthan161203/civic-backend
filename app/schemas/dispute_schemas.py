"""Disputes: a reporter saying a resolved issue is not actually fixed."""

import uuid
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

from app.constants.enums import DisputeStatus
from app.utils.signed_uploads import SignedUploadUrls


class DisputeCreateRequest(BaseModel):
    reason: str = Field(
        ...,
        min_length=10,
        max_length=2000,
        description="Why the issue is not properly resolved",
    )


class DisputeResponse(BaseModel):
    id: uuid.UUID
    issue_id: uuid.UUID
    citizen_id: uuid.UUID
    reason: str
    photos: SignedUploadUrls
    status: DisputeStatus
    admin_notes: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class DisputeReviewRequest(BaseModel):
    """An admin's step on a dispute: start reviewing it, or decide it."""

    status: Literal[DisputeStatus.UNDER_REVIEW, DisputeStatus.ACCEPTED, DisputeStatus.REJECTED]
    admin_notes: Optional[str] = Field(None, max_length=2000)

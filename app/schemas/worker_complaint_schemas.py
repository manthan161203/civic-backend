"""Complaints a citizen files about the worker on an issue they reported."""

import uuid
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

from app.constants.enums import ComplaintReason, ComplaintStatus
from app.utils.signed_uploads import SignedUploadUrls

COMPLAINT_TEXT_MAX_LENGTH = 2000


class WorkerComplaintCreateRequest(BaseModel):
    issue_id: uuid.UUID = Field(
        ..., description="An issue the caller reported; the complaint is about its worker"
    )
    reason: ComplaintReason
    description: str = Field(..., min_length=10, max_length=COMPLAINT_TEXT_MAX_LENGTH)


class WorkerComplaintResponse(BaseModel):
    id: uuid.UUID
    worker_id: uuid.UUID
    # Filled in on admin lists, which the console shows; None elsewhere.
    worker_name: Optional[str] = None
    citizen_id: uuid.UUID
    issue_id: Optional[uuid.UUID] = None
    reason: ComplaintReason
    description: str
    photos: SignedUploadUrls
    status: ComplaintStatus
    admin_notes: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class WorkerComplaintReviewRequest(BaseModel):
    """An admin's step: start investigating, or decide the complaint."""

    status: Literal[
        ComplaintStatus.INVESTIGATING, ComplaintStatus.RESOLVED, ComplaintStatus.DISMISSED
    ]
    admin_notes: Optional[str] = Field(None, max_length=COMPLAINT_TEXT_MAX_LENGTH)


class WorkerComplaintSummaryResponse(BaseModel):
    worker_id: uuid.UUID
    total_complaints: int
    pending: int
    investigating: int
    resolved: int
    dismissed: int

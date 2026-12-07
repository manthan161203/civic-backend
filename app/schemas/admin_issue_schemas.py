"""What an admin does with the issues in their area: list, assign, escalate, delete, unblock."""

import uuid
from typing import Literal, Optional

from pydantic import BaseModel, Field

ADMIN_NOTE_MAX_LENGTH = 500
MAX_BULK_UNBLOCK = 500

AiFlag = Literal["low_confidence", "poor_resolution"]


class IssueAssignRequest(BaseModel):
    worker_id: uuid.UUID = Field(..., description="An active worker inside your area")


class IssueUnblockRequest(BaseModel):
    admin_notes: str = Field(
        ..., min_length=1, max_length=ADMIN_NOTE_MAX_LENGTH, description="Why work can go on"
    )


class BlockResponseRequest(BaseModel):
    """A reply to the worker that leaves the task blocked."""

    message: str = Field(..., min_length=1, max_length=ADMIN_NOTE_MAX_LENGTH)
    resources_provided: Optional[str] = Field(None, max_length=ADMIN_NOTE_MAX_LENGTH)
    can_proceed: bool = False


class BulkUnblockRequest(BaseModel):
    issue_ids: list[uuid.UUID] = Field(..., min_length=1, max_length=MAX_BULK_UNBLOCK)
    admin_notes: str = Field(..., min_length=1, max_length=ADMIN_NOTE_MAX_LENGTH)


class BulkUnblockResponse(BaseModel):
    unblocked_count: int
    total_requested: int
    errors: list[str] = Field(..., description="One line per issue that was not unblocked")


class AdminScopeResponse(BaseModel):
    """The admin's place in the district → taluka → ward hierarchy, for the console's badge."""

    role: str
    district_id: Optional[uuid.UUID] = None
    district_name: Optional[str] = None
    taluka_id: Optional[uuid.UUID] = None
    taluka_name: Optional[str] = None
    ward_id: Optional[uuid.UUID] = None
    ward_name: Optional[str] = None

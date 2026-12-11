"""What an admin does with the issues in their area: list, assign, escalate, delete, unblock."""

import uuid
from typing import Literal, Optional

from pydantic import BaseModel, Field, model_validator

from app.constants.enums import IssuePriority

ADMIN_NOTE_MAX_LENGTH = 500
MAX_BULK_UNBLOCK = 500
MAX_BULK_ACTION_ISSUES = 100

BulkIssueAction = Literal["close", "escalate", "assign", "set_priority"]

AiFlag = Literal["low_confidence", "poor_resolution"]


class IssueAssignRequest(BaseModel):
    worker_id: uuid.UUID = Field(..., description="An active worker inside your area")


class IssueUnblockRequest(BaseModel):
    admin_notes: str = Field(
        ..., min_length=1, max_length=ADMIN_NOTE_MAX_LENGTH, description="Why work can go on"
    )


class BlockResponseRequest(BaseModel):
    """A reply to the worker about a blocked task, kept as an internal comment.

    ``can_proceed`` true clears the block, as unblocking does; false leaves it blocked.
    """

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


class BulkIssueActionRequest(BaseModel):
    """One action on many issues; ``assign`` needs ``worker_id``, ``set_priority`` needs ``priority``."""

    issue_ids: list[uuid.UUID] = Field(..., min_length=1, max_length=MAX_BULK_ACTION_ISSUES)
    action: BulkIssueAction
    worker_id: Optional[uuid.UUID] = None
    priority: Optional[IssuePriority] = None

    @model_validator(mode="after")
    def _action_has_its_value(self) -> "BulkIssueActionRequest":
        if self.action == "assign" and self.worker_id is None:
            raise ValueError("worker_id is required for the assign action")
        if self.action == "set_priority" and self.priority is None:
            raise ValueError("priority is required for the set_priority action")
        return self


class BulkIssueActionResponse(BaseModel):
    processed: int = Field(description="Issues the action changed")
    skipped: int = Field(
        description="Issues not found in your area, deleted, or already in that state"
    )


class AutoAssignOpenResponse(BaseModel):
    assigned: int
    skipped: int = Field(description="Issues tried that no worker could take")
    total_open: int = Field(description="Open, unassigned issues in your area before the run")


class AdminScopeResponse(BaseModel):
    """The admin's place in the district → taluka → ward hierarchy, for the console's badge."""

    role: str
    district_id: Optional[uuid.UUID] = None
    district_name: Optional[str] = None
    taluka_id: Optional[uuid.UUID] = None
    taluka_name: Optional[str] = None
    ward_id: Optional[uuid.UUID] = None
    ward_name: Optional[str] = None

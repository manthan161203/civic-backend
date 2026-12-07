"""Offline sync: actions the app queued without a connection, sent as one batch."""

import uuid
from typing import Any, Optional

from pydantic import AwareDatetime, BaseModel, Field

MAX_SYNC_ACTIONS = 50
CLIENT_ID_MAX_LENGTH = 128

ACTION_MAX_LENGTH = 50


class SyncAction(BaseModel):
    """One queued action. ``client_id`` makes a replayed batch apply each action once."""

    action: str = Field(
        min_length=1,
        max_length=ACTION_MAX_LENGTH,
        description="create_issue | accept_task | start_task | update_location | add_note; "
        "an unknown one fails alone, not the batch",
    )
    issue_id: Optional[uuid.UUID] = Field(default=None, description="Task actions and add_note")
    payload: dict[str, Any] = Field(default_factory=dict)
    timestamp: AwareDatetime = Field(
        description="When it happened offline; at most 7 days ago, with a timezone"
    )
    client_id: str = Field(min_length=1, max_length=CLIENT_ID_MAX_LENGTH)


class SyncRequest(BaseModel):
    actions: list[SyncAction] = Field(..., min_length=1, max_length=MAX_SYNC_ACTIONS)


class SyncResult(BaseModel):
    """One action's outcome; ``duplicate`` means an earlier call already applied it."""

    client_id: str
    success: bool
    duplicate: bool = False
    error: Optional[str] = None
    resource_id: Optional[uuid.UUID] = Field(
        default=None, description="The issue a create_issue filed, for its photo upload"
    )


class SyncResponse(BaseModel):
    processed: int
    results: list[SyncResult]

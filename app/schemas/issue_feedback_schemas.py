"""Upvotes, bookmarks and flags on an issue."""

import uuid
from typing import Optional

from pydantic import BaseModel, Field

from app.constants.enums import FlagReason, FlagStatus


class UpvoteStateResponse(BaseModel):
    """The issue's upvote count and whether the caller has upvoted it."""

    issue_id: uuid.UUID
    upvote_count: int
    user_upvoted: bool


class BookmarkStateResponse(BaseModel):
    """Whether the caller has bookmarked the issue."""

    issue_id: uuid.UUID
    user_bookmarked: bool


class FlagCreateRequest(BaseModel):
    """Report an issue, or one of its comments, for moderation."""

    reason: FlagReason
    details: Optional[str] = Field(None, max_length=1000)
    comment_id: Optional[uuid.UUID] = Field(
        None, description="Set to report this comment of the issue instead of the issue"
    )


class FlagResponse(BaseModel):
    id: uuid.UUID
    issue_id: uuid.UUID
    comment_id: Optional[uuid.UUID] = None
    reason: FlagReason
    status: FlagStatus

    model_config = {"from_attributes": True}

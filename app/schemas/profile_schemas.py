"""Responses for the signed-in user's own account: ``/api/v1/me``."""

import uuid
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field


class _FromAttributes(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ExportedProfile(BaseModel):
    id: uuid.UUID
    phone: Optional[str]
    email: Optional[str]
    name: Optional[str]
    role: str
    ward: Optional[str]
    language: str
    aadhar_verified: bool
    google_linked: bool
    created_at: Optional[datetime]


class ExportedIssue(_FromAttributes):
    id: uuid.UUID
    issue_type: Optional[str]
    severity: Optional[str]
    priority: Optional[str]
    status: Optional[str]
    ward: Optional[str]
    address: Optional[str]
    description: Optional[str]
    upvote_count: Optional[int]
    is_escalated: Optional[bool]
    citizen_rating: Optional[int]
    created_at: Optional[datetime]
    resolved_at: Optional[datetime]


class ExportedNotification(_FromAttributes):
    id: uuid.UUID
    title: Optional[str]
    body: Optional[str]
    type: Optional[str]
    is_read: bool
    created_at: Optional[datetime]


class ExportedRewardTransaction(_FromAttributes):
    points: int
    event_type: str
    note: Optional[str]
    earned_at: Optional[datetime] = Field(validation_alias="created_at")


class ExportedBadge(_FromAttributes):
    badge_key: str
    earned_at: Optional[datetime]


class MyDataExport(BaseModel):
    """Everything the platform holds about one user (the right of access)."""

    exported_at: datetime
    profile: ExportedProfile
    issues_reported: list[ExportedIssue]
    notifications: list[ExportedNotification]
    reward_transactions: list[ExportedRewardTransaction]
    badges_earned: list[ExportedBadge]

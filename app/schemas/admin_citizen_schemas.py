"""Citizens as an admin sees them, inside the admin's area."""

import uuid
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field


class CitizenSummaryResponse(BaseModel):
    """A citizen for admins: their contact details are shown here on purpose."""

    id: uuid.UUID
    name: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    ward: Optional[str] = None
    language: str
    is_active: bool
    google_linked: bool
    aadhar_verified: bool
    total_issues_reported: int = Field(..., description="Live issues the citizen reported")
    created_at: datetime


class CitizenIssueStats(BaseModel):
    total_reported: int
    total_resolved: int = Field(..., description="Resolved or closed")
    total_open: int


class CitizenProfileResponse(BaseModel):
    id: uuid.UUID
    name: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    ward: Optional[str] = None
    language: str
    is_active: bool
    google_linked: bool
    aadhar_verified: bool
    created_at: datetime
    stats: CitizenIssueStats


class AccountActiveResponse(BaseModel):
    id: uuid.UUID
    is_active: bool

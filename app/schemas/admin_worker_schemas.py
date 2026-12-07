"""Workers as an admin manages them: invite, edit, deactivate, locate, report, suggest."""

import uuid
from datetime import date, datetime
from typing import Optional

from pydantic import BaseModel, Field

from app.schemas.auth_schemas import UserResponse

PHONE_PATTERN = r"^\+91\d{10}$"


class WorkerCreateRequest(BaseModel):
    """A new worker. They are invited by email with a temporary password and start inactive
    until their first sign-in."""

    phone: str = Field(..., pattern=PHONE_PATTERN, description="+91 and ten digits; unique")
    email: str = Field(..., description="Unique; the invitation goes here")
    name: Optional[str] = None
    ward: Optional[str] = Field(None, description="Ward name text, kept for display")
    ward_id: Optional[uuid.UUID] = Field(
        None, description="Inside your area; sets the worker's taluka and district"
    )
    taluka_id: Optional[uuid.UUID] = Field(None, description="Used only when no ward is given")
    district_id: Optional[uuid.UUID] = Field(None, description="Used only when no ward is given")
    department: Optional[str] = Field(
        None, description="water | roads | electricity | sanitation | parks | other"
    )


class WorkerUpdateRequest(BaseModel):
    """Only the fields sent change. ``is_active`` false deactivates, as the deactivate route does."""

    name: Optional[str] = None
    phone: Optional[str] = Field(None, pattern=PHONE_PATTERN)
    ward: Optional[str] = None
    ward_id: Optional[uuid.UUID] = Field(None, description="Inside your area")
    department: Optional[str] = None
    is_active: Optional[bool] = None


class WorkerInvitationResponse(BaseModel):
    """The new worker and how the invitation went.

    Only the password's hash is stored, so when the email did not reach the worker the
    calling admin is the last place the password exists, and it is returned here.
    """

    user: UserResponse
    invitation_email_sent: bool
    temp_password: Optional[str] = Field(
        None, description="Only when the email was not delivered; give it to the worker"
    )
    message: str


class WorkerTaskStats(BaseModel):
    tasks_resolved: int = Field(..., description="Finished (resolved or closed) live tasks")
    tasks_pending: int
    avg_rating: Optional[float] = None


class WorkerProfileResponse(UserResponse):
    stats: WorkerTaskStats


class AdminWorkerLocationResponse(BaseModel):
    worker_id: uuid.UUID
    name: str = Field(..., description="Never a phone number")
    ward: Optional[str] = None
    department: Optional[str] = None
    is_online: bool
    is_available: bool
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    location_updated_at: Optional[datetime] = None


class WorkerReportResponse(BaseModel):
    """The worker's issues created in the period, counted the way every board counts."""

    worker_id: uuid.UUID
    name: str
    ward: Optional[str] = None
    department: Optional[str] = None
    period_days: int
    total_assigned: int
    resolved: int
    in_progress: int
    rejected_count: int
    resolution_rate: float
    avg_resolution_hours: Optional[float] = None
    avg_citizen_rating: Optional[float] = None
    five_star_count: int
    by_issue_type: dict[str, int]
    daily_resolved: list["DailyResolvedCount"]


class DailyResolvedCount(BaseModel):
    date: date
    resolved: int


class WorkerSuggestion(BaseModel):
    worker_id: uuid.UUID
    name: str
    distance_km: Optional[float] = Field(None, description="None when either has no GPS")
    open_tasks: int
    is_online: bool
    is_available: bool
    is_on_shift: bool
    score: float = Field(..., description="Lower is better: distance plus a penalty per task")
    reasons: list[str] = Field(..., description="Why this worker ranks here, in plain words")


class WorkerSuggestionsResponse(BaseModel):
    issue_id: uuid.UUID
    suggestions: list[WorkerSuggestion] = Field(..., description="Best first")
    explanation: Optional[str] = Field(
        None,
        description="With ?explain=true: the ranking in a few sentences, workers named #1, #2 by "
        "their place in the list; None when not asked for or AI is unavailable",
    )

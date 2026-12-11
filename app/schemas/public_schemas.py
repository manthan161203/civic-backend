"""What anyone can see without signing in: the ward leaderboard and the issue map."""

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field


class WardLeaderboardEntry(BaseModel):
    """One ward's health score (``ward_health_service``, the same as ``/issues/ward-health``)."""

    rank: int
    ward: str
    score: float
    handling_score: float
    total_issues: int
    resolved_issues: int
    resolution_rate: float
    avg_resolve_hours: Optional[float] = None
    speed_score: float
    avg_rating: Optional[float] = None
    rating_score: float


class PublicIssueMarker(BaseModel):
    """An issue on the public map, without its reporter or full id."""

    id: str = Field(description="The first 8 characters of the issue id")
    issue_type: str
    custom_issue_type_label: Optional[str] = None
    severity: str
    status: str
    latitude: float
    longitude: float
    ward: Optional[str] = None
    upvote_count: int = 0
    created_at: datetime

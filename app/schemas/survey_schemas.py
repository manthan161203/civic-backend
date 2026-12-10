"""Satisfaction surveys: the reporter's verdict on a resolved issue."""

import uuid
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field


class SurveyCreateRequest(BaseModel):
    fully_resolved: bool = Field(..., description="Was the issue fully resolved?")
    speed_rating: int = Field(..., ge=1, le=3, description="1 too slow, 2 acceptable, 3 fast")
    would_report_again: bool = Field(..., description="Would you report again?")
    feedback: Optional[str] = Field(None, max_length=2000)


class SurveyResponse(BaseModel):
    """A survey, without the citizen who wrote it."""

    id: uuid.UUID
    issue_id: uuid.UUID
    fully_resolved: bool
    speed_rating: int
    would_report_again: bool
    feedback: Optional[str] = None
    created_at: datetime

    model_config = {"from_attributes": True}


class SurveyStatsResponse(BaseModel):
    """Survey totals over a period, inside the admin's jurisdiction."""

    period_days: int
    total_responses: int
    fully_resolved_count: int
    would_report_again_count: int
    avg_speed_rating: Optional[float] = None
    speed_breakdown: dict[str, int]

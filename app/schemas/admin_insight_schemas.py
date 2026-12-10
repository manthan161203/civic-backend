"""What an admin's dashboard, charts and insight screens show about their area."""

import uuid
from datetime import date, datetime
from typing import Optional

from pydantic import BaseModel, Field


class AdminDashboardResponse(BaseModel):
    total_open: int
    total_in_progress: int = Field(..., description="Assigned or in progress")
    total_resolved_today: int = Field(..., description="Resolved or closed since local midnight")
    total_issues: int
    avg_resolution_hours: Optional[float] = None
    total_workers_online: int = Field(..., description="Workers in your area who are online")


class CountByKey(BaseModel):
    key: str
    count: int


class AdminAnalyticsResponse(BaseModel):
    period_days: int
    total_in_period: int
    daily_counts: dict[date, int] = Field(..., description="Reported per local calendar day")
    by_type: dict[str, int]
    by_status: dict[str, int]
    by_priority: dict[str, int]
    top_wards: list[CountByKey]


class AiQualityFigures(BaseModel):
    total_issues: int
    analysed: int
    low_confidence: int
    poor_resolutions: int
    avg_confidence: Optional[float] = None
    low_confidence_threshold: float


class ThroughputFigures(BaseModel):
    opened: int
    resolved: int
    resolved_previous: int
    backlog_ratio: Optional[float] = Field(None, description="Above 1: the backlog grew")


class CategoryMovement(BaseModel):
    issue_type: str
    current: int
    previous: int
    delta: int
    change_pct: Optional[float] = None
    notable: bool


class WardAnomaly(BaseModel):
    ward: str
    current: int
    previous: int
    change_pct: float
    direction: str = Field(..., description="up | down")


class AdminInsightsResponse(BaseModel):
    period_days: int
    period_start: datetime
    generated_at: datetime
    ai_quality: AiQualityFigures
    throughput: ThroughputFigures
    movement: list[CategoryMovement]
    anomalies: list[WardAnomaly]
    narrative: Optional[str] = Field(default=None, description="None without AI, or when it failed")
    narrative_generated_at: Optional[datetime] = None


class WardDigestFigures(BaseModel):
    ward_id: uuid.UUID
    ward_name: str
    period_days: int
    opened: int
    opened_previous: int
    resolved: int
    resolved_previous: int
    open_now: int
    overdue_now: int = Field(..., description="Open issues already past their SLA deadline")
    avg_resolution_hours: Optional[float] = None
    top_issue_types: list[CountByKey]


class WardDigestResponse(BaseModel):
    figures: WardDigestFigures
    summary: Optional[str] = Field(default=None, description="None without AI or when switched off")
    summary_generated_at: Optional[datetime] = None


class SlaRiskItem(BaseModel):
    issue_id: uuid.UUID
    id_short: str
    issue_type: str
    priority: str
    status: str
    ward: Optional[str] = None
    hours_remaining: float = Field(..., description="Negative: already past the deadline")
    is_unassigned: bool
    is_blocked: bool
    worker_open_tasks: Optional[int] = Field(None, description="The assigned worker's open tasks")
    reassignment_count: int


class SlaRiskResponse(BaseModel):
    items: list[SlaRiskItem] = Field(..., description="Closest to the deadline first")
    explanation: Optional[str] = Field(
        default=None, description="None without AI or when switched off"
    )
    explanation_generated_at: Optional[datetime] = None

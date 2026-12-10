"""What the admin map shows: the live heatmap, the time machine and the SOS banner."""

import datetime
import uuid
from typing import Optional

from pydantic import BaseModel, Field


class HeatmapPoint(BaseModel):
    id: uuid.UUID
    lat: float
    lng: float
    weight: int = Field(description="3 for high severity, 2 medium, 1 low")
    issue_type: str
    is_sos: bool
    address: Optional[str] = None
    ward_name: Optional[str] = None
    status: str
    description: Optional[str] = None


class HeatmapResponse(BaseModel):
    points: list[HeatmapPoint]
    is_truncated: bool = Field(description="More unfinished issues than the point limit")


class TimeMachinePoint(BaseModel):
    id: uuid.UUID
    lat: float
    lng: float
    weight: int
    issue_type: str
    status: str


class TimeMachineSnapshot(BaseModel):
    date: datetime.date = Field(description="Issues open at the end of this day (UTC)")
    active_count: int
    points: list[TimeMachinePoint]


class TimeMachineResponse(BaseModel):
    snapshots: list[TimeMachineSnapshot]
    is_truncated: bool = Field(description="More issues in the range than the limit")


class SosIssueResponse(BaseModel):
    id: uuid.UUID
    id_short: str
    issue_type: str
    status: str
    address: Optional[str] = None
    ward: Optional[str] = None
    latitude: float
    longitude: float
    created_at: datetime.datetime
    minutes_ago: int

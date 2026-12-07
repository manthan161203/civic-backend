"""Points, levels, badges and the one leaderboard.

Points are always the reward ledger (``reward_transactions``). A completed task is a
live issue the worker finished (resolved or closed). Level and badges are lifetime;
points, tasks completed and the average rating follow the leaderboard's window.
"""

import uuid
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field


class RewardTransactionResponse(BaseModel):
    """One entry in a user's point ledger; negative when points were taken back."""

    id: uuid.UUID
    points: int
    event_type: str
    note: Optional[str] = None
    earned_at: datetime


class EarnedBadgeResponse(BaseModel):
    key: str
    name: str
    description: str
    icon: str
    earned_at: datetime


class BadgeDefinitionResponse(BaseModel):
    """A badge for the gallery, earned or not."""

    key: str
    name: str
    description: str
    icon: str
    role: str = Field(..., description="citizen | worker")


class RewardSummaryResponse(BaseModel):
    """The signed-in user's points, rank among active users of their role, and badges."""

    total_points: int
    rank: int
    level: int
    level_name: str
    next_level_points: Optional[int] = Field(None, description="None at the top level")
    recent_transactions: list[RewardTransactionResponse]
    badges: list[EarnedBadgeResponse]


class LeaderboardEntryResponse(BaseModel):
    rank: int
    user_id: uuid.UUID
    name: str = Field(..., description="Never a phone number")
    ward: Optional[str] = None
    total_points: int = Field(..., description="Ledger points inside the window")
    level: int = Field(..., description="From lifetime points")
    level_name: str
    badge_count: int
    tasks_completed: int = 0
    avg_rating: Optional[float] = None


class AdminWorkerLeaderboardEntryResponse(LeaderboardEntryResponse):
    """A worker's row for admins over them: the public row plus contact and workload."""

    phone: Optional[str] = None
    department: Optional[str] = None
    is_online: bool
    is_available: bool
    tasks_total: int
    tasks_in_progress: int
    resolution_rate: float = Field(..., description="Completed tasks over all tasks, in percent")

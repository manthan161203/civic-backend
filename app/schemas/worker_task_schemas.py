"""A worker's own tasks: the issues assigned to them, and what they do with each one."""

from typing import Optional

from pydantic import BaseModel, Field

TASK_REASON_MAX_LENGTH = 1000


class TaskRejectRequest(BaseModel):
    reason: Optional[str] = Field(
        None, max_length=TASK_REASON_MAX_LENGTH, description="Why the worker turns the task down"
    )


class TaskBlockRequest(BaseModel):
    reason: str = Field(
        ...,
        min_length=3,
        max_length=TASK_REASON_MAX_LENGTH,
        description="What stops the work: equipment, another department, no access",
    )


class WorkerTaskStatsResponse(BaseModel):
    """The worker's day, counted from local midnight."""

    tasks_assigned_today: int
    tasks_completed_today: int
    tasks_pending: int
    avg_rating: Optional[float] = Field(
        None, description="Average citizen rating (1-5) over every rated task; null if none"
    )
    is_online: bool = Field(..., description="The app is open and connected")
    is_available: bool = Field(..., description="Taking new tasks; false for a break")

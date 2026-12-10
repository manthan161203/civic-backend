"""A worker's own settings: availability, live location and weekly shifts."""

import uuid
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field, model_validator

from app.utils.shift_schedule import MAX_SHIFT_MINUTES, minutes_since_midnight, shift_length_minutes

CLOCK_TIME_PATTERN = r"^\d{2}:\d{2}$"
WEEKDAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


class WorkerAvailabilityRequest(BaseModel):
    """Either flag, or both. Auto-assignment needs a worker online and available."""

    is_online: Optional[bool] = Field(default=None, description="The app is open and connected")
    is_available: Optional[bool] = Field(
        default=None, description="Taking new tasks; false for a break while staying online"
    )

    @model_validator(mode="after")
    def _needs_a_flag(self) -> "WorkerAvailabilityRequest":
        if self.is_online is None and self.is_available is None:
            raise ValueError("Send is_online, is_available, or both")
        return self


class WorkerAvailabilityResponse(BaseModel):
    worker_id: uuid.UUID
    is_online: bool
    is_available: bool


class WorkerLocationRequest(BaseModel):
    latitude: float = Field(..., ge=-90, le=90)
    longitude: float = Field(..., ge=-180, le=180)


class WorkerLocationResponse(BaseModel):
    latitude: float
    longitude: float
    updated_at: datetime


class WorkerShiftRequest(BaseModel):
    """Local wall-clock times. An end at or before the start runs past midnight."""

    start_time: str = Field(..., pattern=CLOCK_TIME_PATTERN, description="HH:MM, 24-hour")
    end_time: str = Field(..., pattern=CLOCK_TIME_PATTERN, description="HH:MM, 24-hour")

    @model_validator(mode="after")
    def _is_a_real_shift(self) -> "WorkerShiftRequest":
        minutes_since_midnight(self.start_time)
        minutes_since_midnight(self.end_time)
        if self.start_time == self.end_time:
            raise ValueError("start_time and end_time must differ")
        length = shift_length_minutes(self.start_time, self.end_time)
        if length > MAX_SHIFT_MINUTES:
            raise ValueError(
                f"A shift lasts at most {MAX_SHIFT_MINUTES // 60} hours; this one is "
                f"{length / 60:.1f}"
            )
        return self


class WorkerShiftResponse(BaseModel):
    id: uuid.UUID
    day_of_week: int = Field(..., ge=0, le=6, description="0 = Monday … 6 = Sunday")
    day_name: str
    start_time: str
    end_time: str
    crosses_midnight: bool

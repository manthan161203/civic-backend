"""Weekly shifts as wall-clock times: how long one lasts and whether one covers a moment.

A shift is a day of the week (0 = Monday) and two local "HH:MM" times. An end time at or
before the start time means the shift crosses midnight and ends the next day, as the
worker app has always allowed: 22:00-06:00 on Monday covers Monday night and Tuesday
morning. Equal start and end times are not a shift.
"""

from collections.abc import Iterable
from datetime import datetime

MINUTES_PER_DAY = 24 * 60
DAYS_PER_WEEK = 7
MAX_SHIFT_MINUTES = 12 * 60


def minutes_since_midnight(clock_time: str) -> int:
    """``"HH:MM"`` as minutes since midnight; ValueError unless it is a real time of day."""
    hours_text, minutes_text = clock_time.split(":")
    hours, minutes = int(hours_text), int(minutes_text)
    if not (0 <= hours < 24 and 0 <= minutes < 60):
        raise ValueError(f"{clock_time} is not a time of day")
    return hours * 60 + minutes


def shift_length_minutes(start_time: str, end_time: str) -> int:
    """Length of a shift; one that ends at or before its start runs past midnight."""
    length = minutes_since_midnight(end_time) - minutes_since_midnight(start_time)
    return length if length > 0 else length + MINUTES_PER_DAY


def crosses_midnight(start_time: str, end_time: str) -> bool:
    return minutes_since_midnight(end_time) <= minutes_since_midnight(start_time)


def is_on_shift(shifts: Iterable[tuple[int, str, str]], now: datetime) -> bool:
    """Whether any ``(day_of_week, start_time, end_time)`` shift covers the local ``now``.

    Yesterday's shift counts when it crossed midnight and has not ended yet.
    """
    today = now.weekday()
    yesterday = (today - 1) % DAYS_PER_WEEK
    current = now.hour * 60 + now.minute
    for day_of_week, start_time, end_time in shifts:
        start = minutes_since_midnight(start_time)
        end = minutes_since_midnight(end_time)
        overnight = end <= start
        if day_of_week == today:
            if start <= current < end or (overnight and current >= start):
                return True
        elif day_of_week == yesterday and overnight and current < end:
            return True
    return False

"""When a weekly shift covers a moment, and how routing uses it.

Routing compared "HH:MM" strings for today's shift only, so a night shift (22:00-06:00)
never matched, and a worker with a schedule but no shift today counted as on shift.
"""

import uuid
from datetime import datetime
from types import SimpleNamespace

import pytest

from app.models.worker_shift_model import WorkerShift
from app.services.geo_service import _split_by_shift
from app.utils.shift_schedule import is_on_shift, shift_length_minutes
from tests.conftest import make_user

# 2026-12-07 is a Monday (weekday 0).
MONDAY = 0
TUESDAY = 1


def _at(day: int, clock_time: str) -> datetime:
    hours, minutes = map(int, clock_time.split(":"))
    return datetime(2026, 12, 7 + day, hours, minutes)


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (_at(MONDAY, "21:59"), False),
        (_at(MONDAY, "22:00"), True),
        (_at(MONDAY, "23:30"), True),
        (_at(TUESDAY, "05:59"), True),
        (_at(TUESDAY, "06:00"), False),
        (_at(TUESDAY, "23:00"), False),
    ],
)
def test_night_shift_covers_the_evening_and_the_next_morning(now, expected):
    assert is_on_shift([(MONDAY, "22:00", "06:00")], now) is expected


@pytest.mark.parametrize(
    ("now", "expected"),
    [(_at(MONDAY, "08:59"), False), (_at(MONDAY, "09:00"), True), (_at(MONDAY, "17:00"), False)],
)
def test_day_shift_covers_its_hours_only(now, expected):
    assert is_on_shift([(MONDAY, "09:00", "17:00")], now) is expected


def test_sunday_night_shift_runs_into_monday_morning():
    assert is_on_shift([(6, "23:00", "05:00")], _at(MONDAY, "02:00")) is True


def test_shift_length_counts_past_midnight():
    assert shift_length_minutes("22:00", "06:00") == 8 * 60
    assert shift_length_minutes("09:00", "17:30") == 8 * 60 + 30


def test_routing_counts_a_night_worker_on_shift_and_a_day_off_worker_off(db):
    night_worker = make_user(db, "worker")
    day_off_worker = make_user(db, "worker")
    unscheduled_worker = make_user(db, "worker")
    db.add_all(
        [
            WorkerShift(
                id=uuid.uuid4(),
                worker_id=night_worker.id,
                day_of_week=MONDAY,
                start_time="22:00",
                end_time="06:00",
            ),
            WorkerShift(
                id=uuid.uuid4(),
                worker_id=day_off_worker.id,
                day_of_week=3,
                start_time="09:00",
                end_time="17:00",
            ),
        ]
    )
    db.flush()
    candidates = [
        SimpleNamespace(id=worker.id)
        for worker in (night_worker, day_off_worker, unscheduled_worker)
    ]

    in_shift, out_of_shift = _split_by_shift(candidates, _at(TUESDAY, "03:00"), db)

    assert {worker.id for worker in in_shift} == {night_worker.id, unscheduled_worker.id}
    assert [worker.id for worker in out_of_shift] == [day_off_worker.id]

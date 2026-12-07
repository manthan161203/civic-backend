"""A worker's availability, location and shifts on /api/v1/workers/me and the legacy paths.

Before this, a shift that crossed midnight (22:00-06:00, which the worker app offers) was
refused, and two saves of the same day at once both inserted and the second answered 500.
"""

import pytest
from sqlalchemy import select

from app.constants.enums import UserRole
from app.models.user_model import User
from app.models.worker_shift_model import WorkerShift
from tests.conftest import auth_header
from tests.support.async_db import make_async_user

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio


async def _worker(async_session, **fields):
    return await make_async_user(async_session, UserRole.WORKER, **fields)


async def _user_row(async_session, user_id):
    return await async_session.scalar(
        select(User).where(User.id == user_id).execution_options(populate_existing=True)
    )


# ── Availability and location ─────────────────────────────────────────────────


async def test_worker_availability_sets_both_flags_in_one_call(async_client, async_session):
    worker = await _worker(async_session, is_online=False, is_available=False)

    response = await async_client.put(
        "/api/v1/workers/me/availability",
        headers=auth_header(worker),
        json={"is_online": True, "is_available": True},
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"] == {
        "worker_id": str(worker.id),
        "is_online": True,
        "is_available": True,
    }


async def test_worker_availability_returns_422_without_a_flag(async_client, async_session):
    worker = await _worker(async_session)

    response = await async_client.put(
        "/api/v1/workers/me/availability", headers=auth_header(worker), json={}
    )

    assert response.status_code == 422


async def test_legacy_status_and_availability_keep_their_shapes(async_client, async_session):
    worker = await _worker(async_session, is_online=False, is_available=True)

    status = await async_client.put(
        "/workers/status", headers=auth_header(worker), json={"is_online": True}
    )
    availability = await async_client.put(
        "/workers/availability", headers=auth_header(worker), json={"is_available": False}
    )

    assert status.json() == {"is_online": True}
    assert availability.json() == {
        "worker_id": str(worker.id),
        "is_available": False,
        "is_online": True,
    }


async def test_worker_location_is_stored_with_its_time(async_client, async_session):
    worker = await _worker(async_session)

    response = await async_client.put(
        "/workers/location", headers=auth_header(worker), json={"latitude": 22.3, "longitude": 71.2}
    )

    assert response.status_code == 200, response.text
    assert response.json()["latitude"] == 22.3
    row = await _user_row(async_session, worker.id)
    assert (row.latitude, row.longitude) == (22.3, 71.2)
    assert row.location_updated_at is not None


async def test_worker_settings_return_403_for_a_citizen(async_client, async_session):
    citizen = await make_async_user(async_session)

    response = await async_client.put(
        "/api/v1/workers/me/location",
        headers=auth_header(citizen),
        json={"latitude": 22.3, "longitude": 71.2},
    )

    assert response.status_code == 403


# ── Shifts ────────────────────────────────────────────────────────────────────


async def test_worker_shift_may_cross_midnight(async_client, async_session):
    worker = await _worker(async_session)

    response = await async_client.put(
        "/api/v1/workers/me/shifts/0",
        headers=auth_header(worker),
        json={"start_time": "22:00", "end_time": "06:00"},
    )

    assert response.status_code == 200, response.text
    shift = response.json()["data"]
    assert shift["day_name"] == "Monday"
    assert shift["crosses_midnight"] is True


async def test_legacy_shift_save_accepts_a_night_shift(async_client, async_session):
    worker = await _worker(async_session)

    response = await async_client.post(
        "/workers/shifts",
        headers=auth_header(worker),
        json={"day_of_week": 4, "start_time": "20:00", "end_time": "04:00"},
    )

    assert response.status_code == 201, response.text
    assert response.json()["end_time"] == "04:00"


@pytest.mark.parametrize(
    ("start_time", "end_time"),
    [("09:00", "09:00"), ("06:00", "20:00"), ("20:00", "09:00"), ("25:00", "26:00")],
)
async def test_worker_shift_returns_422_for_an_impossible_shift(
    async_client, async_session, start_time, end_time
):
    worker = await _worker(async_session)

    response = await async_client.put(
        "/api/v1/workers/me/shifts/2",
        headers=auth_header(worker),
        json={"start_time": start_time, "end_time": end_time},
    )

    assert response.status_code == 422


async def test_saving_a_day_twice_keeps_one_shift_with_the_latest_times(
    async_client, async_session
):
    worker = await _worker(async_session)
    headers = auth_header(worker)

    await async_client.put(
        "/api/v1/workers/me/shifts/1",
        headers=headers,
        json={"start_time": "09:00", "end_time": "17:00"},
    )
    second = await async_client.put(
        "/api/v1/workers/me/shifts/1",
        headers=headers,
        json={"start_time": "10:00", "end_time": "18:00"},
    )
    listed = await async_client.get("/workers/shifts", headers=headers)

    assert second.status_code == 200, second.text
    assert [(shift["day_of_week"], shift["start_time"]) for shift in listed.json()] == [
        (1, "10:00")
    ]
    count = await async_client.get("/api/v1/workers/me/shifts", headers=headers)
    assert len(count.json()["data"]) == 1


async def test_deleting_a_shift_removes_it_and_a_missing_one_is_404(async_client, async_session):
    worker = await _worker(async_session)
    async_session.add(
        WorkerShift(worker_id=worker.id, day_of_week=3, start_time="09:00", end_time="17:00")
    )
    await async_session.flush()

    deleted = await async_client.delete("/api/v1/workers/me/shifts/3", headers=auth_header(worker))
    missing = await async_client.delete("/workers/shifts/3", headers=auth_header(worker))

    assert deleted.status_code == 204
    assert missing.status_code == 404

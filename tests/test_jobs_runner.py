"""The jobs loop: when cycles run, and that the cross-process lock is always released.

The loop used to sleep an hour before its first cycle, so every restart or deploy
delayed escalations by an hour. It also took its session-level advisory lock on a
Session that commits during the cycle and hands its connection back to the pool, so
the unlock could run on another connection and leave the lock held.
"""

import pytest
from sqlalchemy import text

from app.core.database import async_engine
from app.jobs import job_runner


class _StopLoop(Exception):
    """Ends the endless loop from inside a test."""


def _sleep_then_stop(after_calls: int):
    calls = 0

    async def fake_sleep(_seconds):
        nonlocal calls
        calls += 1
        if calls >= after_calls:
            raise _StopLoop

    return fake_sleep


@pytest.mark.asyncio
async def test_jobs_loop_runs_a_cycle_as_soon_as_it_starts(monkeypatch):
    cycles = []
    monkeypatch.setattr(
        job_runner, "run_maintenance_cycle", lambda db, last: cycles.append(1) or last
    )
    monkeypatch.setattr(job_runner.asyncio, "sleep", _sleep_then_stop(after_calls=1))

    with pytest.raises(_StopLoop):
        await job_runner.run_jobs_loop()

    assert cycles == [1]


@pytest.mark.asyncio
async def test_jobs_lock_is_released_after_a_cycle_that_commits(monkeypatch):
    def cycle_that_commits(db, last):
        db.execute(text("SELECT 1"))
        db.commit()
        db.execute(text("SELECT 1"))
        return last

    monkeypatch.setattr(job_runner, "run_maintenance_cycle", cycle_that_commits)
    monkeypatch.setattr(job_runner.asyncio, "sleep", _sleep_then_stop(after_calls=2))
    # Idle connections in the pool are what let a commit hand back a different one.
    warm = [await async_engine.connect() for _ in range(2)]
    for connection in warm:
        await connection.close()

    try:
        with pytest.raises(_StopLoop):
            await job_runner.run_jobs_loop()
        async with async_engine.connect() as connection:
            held = (
                await connection.execute(
                    text("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory'")
                )
            ).scalar()
    finally:
        # Drops any connection still holding a leaked lock, and any bound to this test's loop.
        await async_engine.dispose()

    assert held == 0

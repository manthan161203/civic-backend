"""Runs every background job once an hour, in exactly one process.

    python -m app.jobs        (make run-jobs; the `jobs` service in docker-compose)

Each cycle reclaims stale assignments, escalates overdue issues, sends queued
announcement pushes, awards the weekly streak bonus on Sundays and purges expired
rows. ``RUN_BACKGROUND_JOBS`` must be true for this process and false for the API,
and the cycle also takes a Postgres advisory lock, so two runners started by
mistake cannot double-process a cycle (double escalations, double rewards).
"""

import asyncio
import time
import signal

from sqlalchemy import text

from app.core.config import settings, validate_settings
from app.core.logger import get_logger
from app.core.sentry import init_sentry
from app.core.time import now_utc
from app.database import SessionLocal, check_db_connection, dispose_pool, engine
from app.jobs.announcement_push_job import run_announcement_push_pass
from app.jobs.assignment_reclaim_job import run_assignment_reclaim_pass
from app.jobs.cleanup_job import run_cleanup_pass
from app.jobs.escalation_job import run_escalation_pass
from app.services.pool_health_service import PoolHealthCheckThread

logger = get_logger("jobs")

# Arbitrary but fixed application-level lock id for the whole job cycle. Any
# process running the cycle takes this lock; only one can hold it at a time.
JOBS_ADVISORY_LOCK_KEY = 8_471_002_931
JOBS_INTERVAL_SECONDS = 3600


def run_maintenance_cycle(db, last_streak_date=None):
    """Run one full cycle: escalation, weekly streaks, cleanup.

    Args:
        db:               SQLAlchemy session.
        last_streak_date: Date the streak bonus was last granted, so it runs once
                          per Sunday.

    Returns:
        The (possibly updated) ``last_streak_date``.
    """
    # Reclaim before escalating, so an issue whose worker never started it goes
    # back to the open pool in the same cycle rather than escalating to an admin
    # about a worker who was never going to act.
    run_assignment_reclaim_pass(db, timeout_minutes=settings.ASSIGNMENT_TIMEOUT_MINUTES)
    run_escalation_pass(db)
    run_announcement_push_pass(db)

    # Weekly streak check - run once per week (Sunday)
    today = now_utc().date()
    if today.weekday() == 6 and today != last_streak_date:
        from app.services.rewards_service import check_weekly_streaks

        awarded = check_weekly_streaks(db)
        last_streak_date = today
        logger.info(f"Weekly streak check: awarded streak bonus to {awarded} worker(s)")

    run_cleanup_pass(db)
    return last_streak_date


async def run_jobs_loop() -> None:
    """Background task: every hour, run one :func:`run_maintenance_cycle`.

    Tiered escalation chain:
      - Level 1 (1x SLA breach): Escalate to ward_admin
      - Level 2 (2x SLA breach): Escalate to taluka_admin
      - Level 3 (3x SLA breach): Escalate to district_admin + super-admin

    SLA thresholds by priority: urgent 24h, high 48h, medium 72h, low 168h.
    """
    last_streak_date = None

    # The first cycle runs at once: sleeping first delayed escalations by an hour after
    # every restart or deploy. The cycle is blocking database work, so it runs in a
    # thread and the loop stays free to handle SIGTERM. Between cycles the loop delivers
    # queued push notifications and SMS every OUTBOX_POLL_SECONDS.
    next_cycle_at = time.monotonic()
    while True:
        if time.monotonic() >= next_cycle_at:
            last_streak_date = await asyncio.to_thread(run_locked_cycle, last_streak_date)
            next_cycle_at = time.monotonic() + JOBS_INTERVAL_SECONDS
        await asyncio.to_thread(run_outbox_pass)
        await run_moderation()
        await asyncio.sleep(settings.OUTBOX_POLL_SECONDS)


async def run_moderation() -> int:
    """One batch of AI moderation (``moderation_service``); a failure is logged, never raised."""
    from app.core.database import AsyncSessionLocal
    from app.services.moderation_service import is_enabled, run_moderation_pass

    if not is_enabled():
        return 0
    async with AsyncSessionLocal() as session:
        try:
            return await run_moderation_pass(session)
        except Exception as e:
            logger.error(f"AI moderation pass failed: {e}", exc_info=True)
            await session.rollback()
            return 0


def run_outbox_pass() -> int:
    """Deliver the push notifications and SMS that are due (``outbox_service``)."""
    from app.services.outbox_service import drain_outbox

    db = SessionLocal()
    try:
        return drain_outbox(db)
    except Exception as e:
        logger.error(f"Outbox delivery pass failed: {e}", exc_info=True)
        db.rollback()
        return 0
    finally:
        db.close()


def run_locked_cycle(last_streak_date):
    """One :func:`run_maintenance_cycle`, only if no other process is running one.

    Belt and braces on top of RUN_BACKGROUND_JOBS: a session-level advisory lock
    means that even if two processes are configured to run jobs, only one executes a
    cycle. Without it a second runner re-escalates the same issues, sends duplicate
    notifications and grants the weekly streak bonus twice.

    The lock lives on its own connection for the whole cycle. It used to be taken on
    the cycle's Session, which commits along the way and hands its connection back to
    the pool, so the unlock could run on another connection and leave the lock held.
    """
    with engine.connect() as lock_connection:
        holds_lock = bool(
            lock_connection.execute(
                text("SELECT pg_try_advisory_lock(:key)"), {"key": JOBS_ADVISORY_LOCK_KEY}
            ).scalar()
        )
        # End the transaction at once: the lock is session-level, and an idle open
        # transaction would be ended by idle_in_transaction_session_timeout.
        lock_connection.commit()
        if not holds_lock:
            logger.info("Auto-escalation skipped - another process holds the job lock")
            return last_streak_date
        db = SessionLocal()
        try:
            return run_maintenance_cycle(db, last_streak_date)
        except Exception as e:
            # exc_info is not optional here. Without it this handler printed a
            # single line - "can't subtract offset-naive and offset-aware
            # datetimes" - with no traceback and no indication that it had
            # aborted the entire cycle, so escalation, streak rewards, OTP
            # purging and token purging silently did nothing for as long as
            # the service ran.
            logger.error(f"Auto-escalation cycle failed: {e}", exc_info=True)
            db.rollback()
            return last_streak_date
        finally:
            db.close()
            try:
                lock_connection.execute(
                    text("SELECT pg_advisory_unlock(:key)"), {"key": JOBS_ADVISORY_LOCK_KEY}
                )
                lock_connection.commit()
            except Exception as unlock_err:
                logger.warning(f"Could not release the jobs lock: {unlock_err}")


async def main() -> None:
    """Start the background workers and run until interrupted."""
    # The jobs process reports its own errors; before, only the API process started Sentry.
    init_sentry("jobs")
    # Same contract as the API: a production process with an unsafe
    # configuration must not start.
    validate_settings()

    if not settings.RUN_BACKGROUND_JOBS:
        logger.error(
            "RUN_BACKGROUND_JOBS is false — refusing to start the jobs runner, "
            "since it would do nothing. Set it to true for this service."
        )
        raise SystemExit(1)

    if not check_db_connection():
        logger.critical("DATABASE IS UNREACHABLE — jobs will retry on the next cycle")

    logger.info("Background jobs runner started (environment=%s)", settings.ENVIRONMENT)

    pool_monitor = PoolHealthCheckThread(interval_seconds=30, daemon=True)
    pool_monitor.start()

    task = asyncio.create_task(run_jobs_loop())

    # Compose sends SIGTERM on `down`/`stop`; exit cleanly rather than being
    # killed mid-cycle.
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # pragma: no cover - non-POSIX
            pass

    await stop.wait()
    logger.info("Shutdown signal received — stopping background jobs")

    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass

    pool_monitor.stop()
    pool_monitor.join(timeout=5)
    dispose_pool()
    logger.info("Background jobs runner stopped")

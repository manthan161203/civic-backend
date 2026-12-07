"""
Performance and robustness regression tests (Phase 9).
======================================================

These pin down behaviours that were not *wrong* so much as unbounded: work done
in the request path that belonged elsewhere, queries with no ceiling, and retry
logic that made failures slower without making them succeed.
"""

import uuid


from tests.conftest import auth_header, make_user


def _make_issue(db, reporter, **kwargs):
    from app.models.issue_model import Issue

    defaults = dict(
        id=uuid.uuid4(),
        reporter_id=reporter.id,
        issue_type="pothole",
        description="test",
        latitude=23.02,
        longitude=72.57,
        status="open",
        priority="medium",
        severity="medium",
        before_photos=[],
        after_photos=[],
    )
    defaults.update(kwargs)
    issue = Issue(**defaults)
    db.add(issue)
    db.flush()
    return issue


# ── Announcement fan-out moved out of the request path ────────────────────────


def test_jobs_pass_delivers_queued_announcements(db, super_admin):
    from app.jobs.announcement_push_job import run_announcement_push_pass
    from app.models.announcement_model import Announcement
    from app.models.notification_model import Notification

    citizens = [make_user(db, "citizen") for _ in range(3)]
    ann = Announcement(
        id=uuid.uuid4(),
        title="Road closure",
        body="Main St closed",
        author_id=super_admin.id,
        scope="state",
    )
    db.add(ann)
    db.flush()

    assert run_announcement_push_pass(db) == 1
    db.refresh(ann)
    assert ann.push_dispatched_at is not None

    notified = (
        db.query(Notification).filter(Notification.user_id.in_([c.id for c in citizens])).count()
    )
    assert notified == 3


def test_dispatched_announcement_is_not_resent(db, super_admin):
    from app.jobs.announcement_push_job import run_announcement_push_pass
    from app.models.announcement_model import Announcement

    make_user(db, "citizen")
    ann = Announcement(
        id=uuid.uuid4(), title="x", body="y", author_id=super_admin.id, scope="state"
    )
    db.add(ann)
    db.flush()

    assert run_announcement_push_pass(db) == 1
    assert run_announcement_push_pass(db) == 0, "already-dispatched announcement was resent"


# ── Bounded query parameters ──────────────────────────────────────────────────


def test_interval_days_zero_is_rejected(client, super_admin):
    """`current += timedelta(days=0)` never advanced — the loop OOM-killed the pod."""
    response = client.get(
        "/admin/heatmap/timemachine",
        headers=auth_header(super_admin),
        params={"start_date": "2026-01-01", "end_date": "2026-01-02", "interval_days": 0},
    )
    assert response.status_code == 422


# ── Pool monitor shutdown ─────────────────────────────────────────────────────


def test_pool_monitor_stops_without_waiting_out_the_interval():
    """`threading.Event().wait(...)` built a fresh Event each loop.

    Nothing could ever set it, so stop() flipped a flag the sleeping thread
    could not see and join(timeout=5) always timed out.
    """
    import time

    from app.services.pool_monitor import PoolHealthCheckThread

    thread = PoolHealthCheckThread(interval_seconds=300)
    thread.start()
    time.sleep(0.3)

    started = time.monotonic()
    thread.stop()
    thread.join(timeout=5)

    assert not thread.is_alive(), "monitor thread did not stop"
    assert time.monotonic() - started < 2, "stop() waited out the sleep interval"


def test_pool_health_handles_non_numeric_stats():
    """database.py yields the string 'N/A' when the pool lacks an attribute.

    `'N/A' < pool_size * 0.8` raised TypeError, so the endpoint reported
    "unknown" instead of a real assessment.
    """
    from app.services.pool_monitor import assess_pool_health

    result = assess_pool_health({"checked_out": "N/A", "pool_size": 5, "overflow": "N/A"})
    assert result["status"] in ("healthy", "warning", "critical")

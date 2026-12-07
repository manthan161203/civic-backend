"""
Endpoint correctness regression tests (Phase 8).
================================================

Endpoints that returned 200 while doing the wrong thing, or 500 unconditionally.
"""

import uuid
from datetime import timedelta


from app.core.time import now_utc


def _make_issue(db, reporter, **kwargs):
    from app.models.issue_model import Issue

    defaults = dict(
        id=uuid.uuid4(),
        reporter_id=reporter.id,
        issue_type="pothole",
        description="test issue",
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


# Comment access moved to tests/test_issue_comments.py with the comments domain (/api/v1).


# Survey access moved to tests/test_issue_surveys.py with the surveys domain (/api/v1).


# ── Pagination metadata ───────────────────────────────────────────────────────


def test_pagination_metadata_is_correct_for_page_size():
    """page/size callers had their values silently dropped by the schema."""
    from app.schemas.issue_schemas import IssueListResponse

    r = IssueListResponse(items=[], total=900, page=5, size=20)
    assert (r.page, r.size, r.limit, r.offset, r.pages) == (5, 20, 20, 80, 45)


def test_pagination_metadata_is_correct_for_limit_offset():
    from app.schemas.issue_schemas import IssueListResponse

    r = IssueListResponse(items=[], total=900, limit=50, offset=100)
    assert (r.page, r.size, r.limit, r.offset, r.pages) == (3, 50, 50, 100, 18)


# ── Photo limit ───────────────────────────────────────────────────────────────


def test_photo_limit_comes_from_settings():
    """`hasattr(globals(), name)` is always False, so this was hardwired to 10."""
    from app.core.config import settings

    assert isinstance(settings.MAX_PHOTOS_PER_ISSUE, int)
    assert settings.MAX_PHOTOS_PER_ISSUE > 0


# ── Assignment reclaim ────────────────────────────────────────────────────────


def test_assigned_at_is_stamped_automatically(db, citizen, worker):
    """Eight code paths assign a worker; none of them set a timestamp by hand."""
    issue = _make_issue(db, citizen)
    assert issue.assigned_at is None

    issue.assigned_worker_id = worker.id
    db.flush()
    assert issue.assigned_at is not None


def test_unassigning_clears_assigned_at(db, citizen, worker):
    issue = _make_issue(db, citizen, assigned_worker_id=worker.id)
    assert issue.assigned_at is not None
    issue.assigned_worker_id = None
    db.flush()
    assert issue.assigned_at is None


def test_stale_assignment_is_reclaimed(db, citizen, worker):
    """The old worker_utils queried a `queued` status and `queued_at` column.

    Neither exists, so the AttributeError was caught and the function reported
    {"processed": 0, "failed": 0} — a clean success for something that could
    never run.
    """
    from app.jobs.assignment_reclaim_job import run_assignment_reclaim_pass

    issue = _make_issue(db, citizen, assigned_worker_id=worker.id, status="assigned")
    issue.assigned_at = now_utc() - timedelta(hours=3)
    db.flush()

    assert run_assignment_reclaim_pass(db, timeout_minutes=60) == 1
    db.refresh(issue)
    assert issue.status == "open"
    assert issue.assigned_worker_id is None
    assert str(worker.id) in (issue.rejected_by_ids or [])


def test_fresh_assignment_is_not_reclaimed(db, citizen, worker):
    from app.jobs.assignment_reclaim_job import run_assignment_reclaim_pass

    issue = _make_issue(db, citizen, assigned_worker_id=worker.id, status="assigned")
    db.flush()
    assert run_assignment_reclaim_pass(db, timeout_minutes=60) == 0
    db.refresh(issue)
    assert issue.status == "assigned"


def test_in_progress_work_is_not_reclaimed(db, citizen, worker):
    """A worker who started the job keeps it however long it takes."""
    from app.jobs.assignment_reclaim_job import run_assignment_reclaim_pass

    issue = _make_issue(db, citizen, assigned_worker_id=worker.id, status="in_progress")
    issue.assigned_at = now_utc() - timedelta(days=5)
    db.flush()
    assert run_assignment_reclaim_pass(db, timeout_minutes=60) == 0


# ── Structured logging ────────────────────────────────────────────────────────


def test_extra_fields_reach_json_logs():
    """`extra=` sets top-level attributes; the formatter looked for custom_fields.

    So every audit field the application logged was dropped in production.
    """
    import json
    import logging

    from app.core.logger import JSONFormatter

    record = logging.LogRecord(
        name="t",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="override granted",
        args=(),
        exc_info=None,
    )
    record.audit = True
    record.admin_id = "abc-123"

    payload = json.loads(JSONFormatter().format(record))
    assert payload["audit"] is True
    assert payload["admin_id"] == "abc-123"
    assert payload["message"] == "override granted"

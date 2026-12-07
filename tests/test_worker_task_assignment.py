"""Auto-assignment counts a worker's tasks again after locking the worker's row.

The ranking counted tasks before anything was locked, so two issues assigned at the same
moment could both go to a worker who had room for only one more, past MAX_ACTIVE_TASKS.
The test stands in for the parallel request by handing auto_assign a ranking that is
already stale: the first choice filled up after it was ranked.
"""

import uuid

from app.models.issue_model import Issue
from app.services import geo_service
from app.services.geo_service import MAX_ACTIVE_TASKS, auto_assign
from tests.conftest import make_user


def _issue(db, reporter, **fields):
    defaults = dict(
        id=uuid.uuid4(),
        reporter_id=reporter.id,
        issue_type="pothole",
        description="test issue",
        latitude=22.3,
        longitude=71.2,
        status="open",
        priority="medium",
        severity="medium",
        before_photos=[],
        after_photos=[],
    )
    defaults.update(fields)
    issue = Issue(**defaults)
    db.add(issue)
    db.flush()
    return issue


def test_auto_assign_skips_a_worker_who_filled_up_after_the_ranking(db, monkeypatch):
    reporter = make_user(db, "citizen")
    full_worker = make_user(db, "worker", is_online=True, is_available=True)
    free_worker = make_user(db, "worker", is_online=True, is_available=True)
    for _ in range(MAX_ACTIVE_TASKS):
        _issue(db, reporter, status="assigned", assigned_worker_id=full_worker.id)
    issue = _issue(db, reporter)

    def stale_ranking(*args, exclude_worker_ids=None, **kwargs):
        return free_worker if full_worker.id in (exclude_worker_ids or []) else full_worker

    monkeypatch.setattr(geo_service, "find_nearest_worker", stale_ranking)

    assert auto_assign(issue, db) is True
    assert issue.assigned_worker_id == free_worker.id


def test_auto_assign_still_uses_an_overloaded_worker_when_nobody_else_is_left(db, monkeypatch):
    reporter = make_user(db, "citizen")
    full_worker = make_user(db, "worker", is_online=True, is_available=True)
    for _ in range(MAX_ACTIVE_TASKS):
        _issue(db, reporter, status="assigned", assigned_worker_id=full_worker.id)
    issue = _issue(db, reporter)

    def only_the_full_worker(*args, exclude_worker_ids=None, **kwargs):
        return None if full_worker.id in (exclude_worker_ids or []) else full_worker

    monkeypatch.setattr(geo_service, "find_nearest_worker", only_the_full_worker)

    assert auto_assign(issue, db) is True
    assert issue.assigned_worker_id == full_worker.id

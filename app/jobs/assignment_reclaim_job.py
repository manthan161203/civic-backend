"""Return issues to the open pool when the assigned worker never started them."""

from datetime import timedelta

from app.core.logger import get_logger
from app.core.time import now_utc

logger = get_logger("jobs")


def run_assignment_reclaim_pass(db, timeout_minutes: int = 60, now=None) -> int:
    """Reclaim assignments a worker never started, so the issue is not stranded.

    An issue sitting in ``assigned`` long after the worker was given it means the
    worker is not going to act on it. Left alone it stays invisible to routing
    forever: it is not ``open``, so auto-assignment skips it, and it is not
    ``in_progress``, so nobody is working it. It just ages until the escalation
    pass starts paging admins about an issue no one ever picked up.

    Reclaiming sets it back to ``open`` and records the worker in
    ``rejected_by_ids`` so the router does not immediately hand it back to the
    same person.

    This is the feature ``app/services/worker_utils.py`` claimed to implement. It
    could not: it filtered on ``Issue.status == "queued"`` and ``Issue.queued_at``,
    neither of which exists, so the ``AttributeError`` was caught and the function
    returned ``{"processed": 0, "failed": 0}`` — a clean success metric for a
    subsystem that had never run. The module was unreferenced and is now deleted.

    Args:
        db:              SQLAlchemy session.
        timeout_minutes: How long an untouched assignment may sit before reclaim.
        now:             Override for the current time.

    Returns:
        Number of issues reclaimed.
    """
    from app.models.issue_model import Issue

    now = now or now_utc()
    cutoff = now - timedelta(minutes=timeout_minutes)

    stale = (
        db.query(Issue)
        .filter(
            Issue.status == "assigned",
            Issue.assigned_worker_id.isnot(None),
            Issue.assigned_at.isnot(None),
            Issue.assigned_at < cutoff,
            Issue.is_deleted == False,  # noqa: E712
        )
        # A request may be changing one of these right now (a worker starting the task);
        # leave it to them instead of overwriting their change. It is reclaimed next hour
        # if it is still unstarted.
        .with_for_update(skip_locked=True)
        .all()
    )
    if not stale:
        return 0

    for issue in stale:
        previous_worker_id = str(issue.assigned_worker_id)

        # Remember the refusal so routing does not hand it straight back.
        rejected = list(issue.rejected_by_ids or [])
        if previous_worker_id not in rejected:
            rejected.append(previous_worker_id)
        issue.rejected_by_ids = rejected

        issue.assigned_worker_id = None  # listener clears assigned_at
        issue.status = "open"
        issue.reassignment_count = (issue.reassignment_count or 0) + 1

        logger.warning(
            "Reclaimed issue %s from worker %s after %d minutes unstarted",
            str(issue.id)[:8],
            previous_worker_id[:8],
            timeout_minutes,
        )

    db.commit()
    logger.info("Assignment reclaim: %d issue(s) returned to the open pool", len(stale))
    return len(stale)

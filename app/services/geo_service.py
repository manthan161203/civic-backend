"""
Geo Routing Service
===================
Finds the nearest available worker and auto-assigns issues using GPS data.

Uses a composite scoring function that balances proximity and workload.

Composite score (lower = better):
    score = distance_km + (active_task_count × WORKLOAD_PENALTY_KM)

``WORKLOAD_PENALTY_KM`` is treated as an equivalent distance penalty per
active task.  With the default value of 1.0 km, a worker 2 km away with
0 active tasks (score = 2.0) beats a worker 1 km away with 3 active tasks
(score = 1 + 3 = 4.0).

Search priority:
1. Same-ward workers with matching department + GPS → lowest composite score.
2. Same-ward workers with matching department, no GPS → fewest active tasks.
3. Any online + available worker with matching department + GPS → lowest composite score.
4. Any online + available worker (no department match) with GPS → lowest composite score.
5. Any online + available worker → fewest active tasks (fallback).

Department routing:
If the issue has a ``department`` set, workers with a matching ``department``
are preferred. Workers with no department set (None) are included as fallback.

Availability:
Only workers with ``is_available=True`` AND ``is_online=True`` are considered.
This allows workers to pause assignments (break, lunch) without going offline.

Shift awareness:
If a worker has active shifts configured, the current time is checked against
their shift for today. Workers outside their shift window are deprioritized
(still used as final fallback if no one else available).
"""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, List, Optional

from sqlalchemy.orm import Session
from sqlalchemy import func, select

from app.core.time import now_local
from app.core.logger import get_logger
from app.utils.geo_math import haversine_km
from app.utils.issue_type_label import build_issue_type_label

if TYPE_CHECKING:
    from app.models.user_model import User

logger = get_logger("geo")

# Distance penalty (km) added to score per active task a worker already holds.
# Increase to spread work more aggressively at the cost of distance optimality.
WORKLOAD_PENALTY_KM = 1.0

# Hard cap on active tasks — workers at or above this threshold are skipped
# unless they are the only option.
MAX_ACTIVE_TASKS = 10

# How many workers auto-assignment locks and re-counts before it settles for an
# overloaded one; each attempt skips a worker who filled up while it was ranking.
MAX_ASSIGNMENT_ATTEMPTS = 3


def _active_task_count(worker_id, db: Session) -> int:
    """Return the number of non-terminal tasks currently assigned to a worker."""
    from app.models.issue_model import Issue

    return (
        db.query(func.count(Issue.id))
        .filter(
            Issue.assigned_worker_id == worker_id,
            Issue.status.in_(["assigned", "in_progress"]),
        )
        .scalar()
        or 0
    )


def find_nearest_worker(
    lat: float,
    lng: float,
    ward: Optional[str],
    db: Session,
    exclude_worker_ids: Optional[List[uuid.UUID]] = None,
    exclude_worker_id: Optional[uuid.UUID] = None,  # kept for backwards compat
    department: Optional[str] = None,
    district_id: Optional[uuid.UUID] = None,
) -> Optional["User"]:
    """Find the best available worker using a composite distance + workload score.

    Args:
        lat:                 Latitude of the issue location.
        lng:                 Longitude of the issue location.
        ward:                Ward string of the issue (for same-ward preference).
        db:                  SQLAlchemy database session.
        exclude_worker_ids:  List of worker UUIDs to skip (all prior rejecters).
        exclude_worker_id:   Single UUID to skip (backwards-compatible alias).
        department:          Preferred department (water/roads/etc.) for routing.
        district_id:         Only consider workers in this district (through their ward,
                             taluka or district). None keeps the whole state, for an issue
                             that has no ward.

    Returns:
        User ORM object of the best worker, or None if no workers available.
    """
    from app.models.user_model import User

    # Merge both exclusion params
    excluded = set()
    if exclude_worker_ids:
        excluded.update(exclude_worker_ids)
    if exclude_worker_id:
        excluded.add(exclude_worker_id)

    try:
        base_query = db.query(User).filter(
            User.role == "worker",
            User.is_online == True,
            User.is_available == True,
            User.is_active == True,
        )
        if excluded:
            base_query = base_query.filter(User.id.notin_(excluded))
        if district_id is not None:
            from app.core.deps import user_in_area

            base_query = base_query.filter(user_in_area(district_id=district_id))

        all_candidates = base_query.all()
        if not all_candidates:
            logger.info(f"No online/available workers found (ward={ward}, dept={department})")
            return None

        # Pre-fetch active task counts for all candidates in one query
        from app.models.issue_model import Issue

        worker_ids = [w.id for w in all_candidates]
        rows = (
            db.query(Issue.assigned_worker_id, func.count(Issue.id))
            .filter(
                Issue.assigned_worker_id.in_(worker_ids),
                Issue.status.in_(["assigned", "in_progress"]),
            )
            .group_by(Issue.assigned_worker_id)
            .all()
        )
        task_counts = {str(row[0]): row[1] for row in rows}

        # Split overloaded workers out — only used as last resort
        normal = [w for w in all_candidates if task_counts.get(str(w.id), 0) < MAX_ACTIVE_TASKS]
        overloaded = [
            w for w in all_candidates if task_counts.get(str(w.id), 0) >= MAX_ACTIVE_TASKS
        ]

        # Separate candidates by shift compliance.
        #
        # Local time, not UTC. WorkerShift.start_time/end_time are String(5)
        # wall-clock values an admin typed ("09:00"), which are local. Comparing
        # them against a UTC "%H:%M" meant that at 10:00 IST the server computed
        # "04:30" and every `"09:00" <= "04:30"` test failed — so every worker
        # with a configured shift was classified out-of-shift for the entire
        # working day and demoted below workers who had no shift at all. Shift
        # routing did the exact opposite of what it advertises.
        now = now_local()
        in_shift_normal, out_of_shift_normal = _split_by_shift(normal, now, db)
        in_shift_over, out_of_shift_over = _split_by_shift(overloaded, now, db)

        # Priority order: in-shift normal → out-of-shift normal → in-shift overloaded → out-of-shift overloaded
        for candidates in (in_shift_normal, out_of_shift_normal, in_shift_over, out_of_shift_over):
            result = _select_best(candidates, lat, lng, ward, department, task_counts)
            if result:
                return result

        logger.info(f"No suitable worker found (ward={ward}, dept={department})")
        return None

    except Exception as e:
        logger.error(f"Error finding nearest worker: {e}", exc_info=True)
        return None


def find_issue_district_id(issue, db: Session) -> Optional[uuid.UUID]:
    """The district an issue's ward belongs to, or None when the issue has no ward."""
    if issue.ward_id is None:
        return None
    from app.models.location_model import Taluka, Ward

    return db.scalar(
        select(Taluka.district_id)
        .join(Ward, Ward.taluka_id == Taluka.id)
        .where(Ward.id == issue.ward_id)
    )


def rejected_worker_ids(issue) -> List[uuid.UUID]:
    """The workers who rejected this issue, skipping malformed entries."""
    rejected = []
    for worker_id in issue.rejected_by_ids or []:
        try:
            rejected.append(uuid.UUID(str(worker_id)))
        except ValueError:
            logger.warning("Issue %s has a malformed rejected worker id", issue.id)
    return rejected


def auto_assign(issue, db: Session, *, notify_admins_if_unassigned: bool = True) -> bool:
    """Find the best worker and assign them to the issue.

    Respects issue department for routing.
    Updates ``issue.assigned_worker_id`` and ``issue.status`` in-place.
    The caller must call ``db.commit()`` to persist changes.

    FIX: HIGH PRIORITY BUG #5 - No worker found case
    Now notifies admins when no worker is available for manual assignment.

    Args:
        issue: Issue ORM object to assign.
        db:    SQLAlchemy database session.
        notify_admins_if_unassigned: tell the admins over the issue's ward (its ward,
            taluka and district admins) and the super admins when no worker is found. An
            admin's own sweep turns it off: they get the count, not one alert per issue.

    Returns:
        True if a worker was found and assigned, False otherwise.
    """
    # Stay inside the issue's district and skip anyone who already turned it down.
    worker = _choose_and_lock_worker(
        issue,
        db,
        excluded_ids=rejected_worker_ids(issue),
        district_id=find_issue_district_id(issue, db),
    )
    if not worker:
        logger.warning(
            f"No available worker for issue {issue.id}",
            extra={
                "issue_id": str(issue.id),
                "ward": issue.ward,
                "department": getattr(issue, "department", None),
                "type": issue.issue_type,
            },
        )

        if not notify_admins_if_unassigned:
            return False
        # Notify admins for manual assignment
        try:
            from app.services.notification_service import notify_localized
            from app.models.user_model import User as UserModel
            from app.repositories.user_repository import admins_over_ward_filter

            # Only the super admins were told, so the ward, taluka and district admins who
            # assign by hand never saw it in their inbox (B26).
            admins = (
                db.query(UserModel)
                .filter(UserModel.is_active.is_(True), admins_over_ward_filter(issue.ward_id))
                .all()
            )

            for admin in admins:
                notify_localized(
                    db=db,
                    user=admin,
                    key="manual_assignment_required",
                    # "alert" is not a notification_type, so this insert failed and the
                    # admins were never told an issue needed a worker by hand.
                    notification_type="system",
                    issue_id=str(issue.id),
                    issue_id_short=str(issue.id)[:8],
                    issue_type=build_issue_type_label(
                        issue.issue_type, issue.custom_issue_type_label
                    ),
                    ward=issue.ward or "unknown",
                    department=getattr(issue, "department", None) or "none",
                )

            if admins:
                logger.info(
                    f"Notified {len(admins)} admin(s) for manual assignment of issue {issue.id}",
                    extra={"issue_id": str(issue.id), "admin_count": len(admins)},
                )
        except Exception as e:
            logger.error(f"Failed to notify admins of manual assignment need: {e}", exc_info=True)

        return False

    issue.assigned_worker_id = worker.id
    issue.status = "assigned"
    logger.info(
        f"Auto-assigned issue {issue.id} to worker {worker.id} (ward={worker.ward}, dept={worker.department})"
    )
    return True


# ── Private helpers ───────────────────────────────────────────────────────────


def _lock_worker(worker_id: uuid.UUID, db: Session) -> None:
    """Hold the worker's row until the assigning transaction ends."""
    from app.models.user_model import User

    db.execute(select(User.id).where(User.id == worker_id).with_for_update())


def _choose_and_lock_worker(
    issue, db: Session, *, excluded_ids: List[uuid.UUID], district_id: Optional[uuid.UUID]
):
    """The best worker, locked, with a workload counted after the lock was taken.

    The ranking counts each worker's tasks before anything is locked, so two issues
    assigned at the same moment both saw a worker with room for one more task and both
    went to them, past ``MAX_ACTIVE_TASKS``. The chosen worker's row is now locked, which
    makes a parallel assignment of the same worker wait for this one, and the count is
    taken again. A worker who filled up meanwhile is skipped for the next best; when only
    overloaded workers remain, the first one is still used, as the ranking always allowed.
    """
    excluded = list(excluded_ids)
    first_overloaded = None
    for _ in range(MAX_ASSIGNMENT_ATTEMPTS):
        worker = find_nearest_worker(
            issue.latitude,
            issue.longitude,
            issue.ward,
            db,
            exclude_worker_ids=excluded,
            department=getattr(issue, "department", None),
            district_id=district_id,
        )
        if worker is None:
            break
        _lock_worker(worker.id, db)
        if _active_task_count(worker.id, db) < MAX_ACTIVE_TASKS:
            return worker
        if first_overloaded is None:
            first_overloaded = worker
        excluded.append(worker.id)
    return first_overloaded


def composite_score(distance_km: float, active_tasks: int) -> float:
    """Lower score = better candidate."""
    return distance_km + (active_tasks * WORKLOAD_PENALTY_KM)


def _select_best(
    candidates: list,
    lat: float,
    lng: float,
    ward: Optional[str],
    department: Optional[str],
    task_counts: dict,
):
    """Pick the best worker using ward + department preference + composite score."""
    if not candidates:
        return None

    # Filter by department preference
    dept_match = [w for w in candidates if department and w.department == department]
    dept_any = [w for w in candidates if not w.department]
    dept_candidates = dept_match or dept_any or candidates

    # Prefer same-ward workers
    same_ward = [w for w in dept_candidates if ward and w.ward == ward] if ward else []
    search_pool = same_ward if same_ward else dept_candidates

    # Score workers with GPS using composite distance + workload
    with_gps = [w for w in search_pool if w.latitude and w.longitude]
    if with_gps:
        best = min(
            with_gps,
            key=lambda w: composite_score(
                haversine_km(lat, lng, w.latitude, w.longitude),
                task_counts.get(str(w.id), 0),
            ),
        )
        dist = round(haversine_km(lat, lng, best.latitude, best.longitude), 2)
        tasks = task_counts.get(str(best.id), 0)
        score = round(composite_score(dist, tasks), 2)
        logger.info(
            f"Selected worker {best.id} (dist={dist}km, active_tasks={tasks}, "
            f"score={score}, ward={best.ward}, dept={best.department})"
        )
        return best

    # Fallback: worker with fewest active tasks (no GPS)
    if search_pool:
        best = min(search_pool, key=lambda w: task_counts.get(str(w.id), 0))
        logger.info(
            f"No GPS data, selecting least-loaded candidate: {best.id} "
            f"(active_tasks={task_counts.get(str(best.id), 0)})"
        )
        return best

    return None


def _split_by_shift(candidates: list, now: datetime, db: Session):
    """Split candidates into those on shift at the local ``now`` and those off it.

    A worker with no shifts at all is always on shift. A worker with a schedule is on
    shift only while one of their shifts covers ``now``, including yesterday's shift
    that crossed midnight. Before, a worker with no shift today counted as on shift,
    and a shift like 22:00-06:00 never matched at all.

    Returns:
        (in_shift, out_of_shift) — two lists of User objects.
    """
    from app.models.worker_shift_model import WorkerShift
    from app.utils.shift_schedule import is_on_shift

    worker_ids = [w.id for w in candidates]
    shifts_by_worker: dict[uuid.UUID, list[tuple[int, str, str]]] = {}
    for shift in (
        db.query(WorkerShift)
        .filter(WorkerShift.worker_id.in_(worker_ids), WorkerShift.is_active.is_(True))
        .all()
    ):
        shifts_by_worker.setdefault(shift.worker_id, []).append(
            (shift.day_of_week, shift.start_time, shift.end_time)
        )

    in_shift, out_of_shift = [], []
    for worker in candidates:
        schedule = shifts_by_worker.get(worker.id)
        if schedule is None or is_on_shift(schedule, now):
            in_shift.append(worker)
        else:
            out_of_shift.append(worker)
    return in_shift, out_of_shift

"""
Rewards Service — Points and Badges
=====================================
All reward logic lives here. Routes and other services call these functions
after key events occur. Every call is non-fatal — reward failures never
block the main action (issue creation, resolution, etc.).

Usage:
    from app.services.rewards_service import award_event

    # Award points for an event (also checks badge unlocks automatically):
    award_event(db, user_id=citizen.id, event="report_issue", reference_id=issue.id)
    award_event(db, user_id=worker.id, event="resolve_issue", reference_id=issue.id)

Public API:
    award_event(db, user_id, event, reference_id=None) -> None
    award_resolution / reverse_resolution: a resolution's points, paid and taken back
    check_weekly_streaks(db) -> int
Summaries and leaderboards are read in ``app/services/leaderboard_service.py``.
"""

import uuid
from datetime import timedelta
from typing import Optional, cast

from sqlalchemy import func, text as sa_text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from app.core.time import now_utc
from app.core.logger import get_logger

logger = get_logger("rewards")

# ── Point values ──────────────────────────────────────────────────────────────

POINT_VALUES: dict[str, int] = {
    # Citizen events
    "report_issue": 10,
    "issue_resolved": 20,
    "vote_received": 5,
    "rate_issue": 5,
    "aadhar_verified": 50,
    "first_report": 25,  # one-time bonus
    # Worker events
    "resolve_issue": 30,
    "five_star_rating": 25,
    "fast_resolve": 15,
    "weekly_streak": 20,
    "first_resolution": 25,  # one-time bonus
}

# ── Badge definitions ─────────────────────────────────────────────────────────
# key → {name, description, icon, check_fn_name}
# check_fn_name must match a function in _BADGE_CHECKS below.

BADGE_DEFINITIONS: dict[str, dict] = {
    # ── Citizen badges ────────────────────────────────────────────
    "first_report": {
        "name": "First Report",
        "description": "Filed your first civic issue",
        "icon": "flag",
        "role": "citizen",
    },
    "reporter_10": {
        "name": "Active Reporter",
        "description": "Filed 10 civic issues",
        "icon": "checklist",
        "role": "citizen",
    },
    "reporter_50": {
        "name": "Super Reporter",
        "description": "Filed 50 civic issues",
        "icon": "star",
        "role": "citizen",
    },
    "verified_citizen": {
        "name": "Verified Citizen",
        "description": "Completed Aadhaar KYC verification",
        "icon": "verified",
        "role": "citizen",
    },
    "community_voice": {
        "name": "Community Voice",
        "description": "Your issues have received 50+ upvotes total",
        "icon": "speaker",
        "role": "citizen",
    },
    "engaged_citizen": {
        "name": "Engaged Citizen",
        "description": "Rated 10 resolved issues",
        "icon": "star_fill",
        "role": "citizen",
    },
    # ── Worker badges ─────────────────────────────────────────────
    "first_resolution": {
        "name": "First Resolution",
        "description": "Resolved your first civic issue",
        "icon": "hammer",
        "role": "worker",
    },
    "resolver_10": {
        "name": "Dedicated Worker",
        "description": "Resolved 10 issues",
        "icon": "strength",
        "role": "worker",
    },
    "resolver_100": {
        "name": "Century Resolver",
        "description": "Resolved 100 issues",
        "icon": "trophy",
        "role": "worker",
    },
    "fast_responder": {
        "name": "Fast Responder",
        "description": "Resolved 10 issues within 24 hours",
        "icon": "bolt",
        "role": "worker",
    },
    "top_rated": {
        "name": "Top Rated",
        "description": "Received 20 five-star ratings",
        "icon": "spark",
        "role": "worker",
    },
    "streak_master": {
        "name": "Streak Master",
        "description": "Completed 4 consecutive weeks without a rejection",
        "icon": "flame",
        "role": "worker",
    },
}


# Namespace for deriving stable reference_ids for events that repeat on a
# schedule rather than against a row. reference_id is a UUID column, so a period
# key like "2026-W30" has to be hashed into one.
_PERIOD_NAMESPACE = uuid.UUID("6f1b7e4c-9a2d-4f8b-8c3e-1d5a7b9c0e2f")


def reference_for_period(event: str, user_id: uuid.UUID, period: str) -> uuid.UUID:
    """Build a deterministic reference_id for a per-period award.

    Args:
        event:   Reward event key, e.g. ``"weekly_streak"``.
        user_id: The user being awarded.
        period:  A stable label for the period, e.g. ``"2026-W30"``.

    Returns:
        The same UUID every time for the same three inputs, so re-running the
        job in the same period hits the idempotency constraint instead of
        paying out again.
    """
    return uuid.uuid5(_PERIOD_NAMESPACE, f"{event}:{user_id}:{period}")


def _insert_reward_row(
    db: Session,
    user_id: uuid.UUID,
    event: str,
    points: int,
    reference_id: Optional[uuid.UUID],
    note: Optional[str],
) -> bool:
    """Add one ledger row unless the same (user, event, reference) is already there.

    Does not commit. True when the row was inserted.
    """
    from app.models.reward_model import RewardTransaction

    stmt = (
        pg_insert(RewardTransaction.__table__)
        .values(
            id=uuid.uuid4(),
            user_id=user_id,
            points=points,
            event_type=event,
            reference_id=reference_id,
            note=note or f"+{points} for {event}",
        )
        # Index inference, not `constraint=`. uq_reward_event_reference is a
        # *partial* unique index, and Postgres only accepts ON CONFLICT ON
        # CONSTRAINT for real constraints — a partial index has to be matched
        # by repeating its columns and its WHERE predicate.
        .on_conflict_do_nothing(
            index_elements=["user_id", "event_type", "reference_id"],
            index_where=sa_text("reference_id IS NOT NULL"),
        )
    )
    return bool(cast(CursorResult, db.execute(stmt)).rowcount)


# Badges that also pay a one-time bonus, under the POINT_VALUES key of the same name.
BADGE_BONUS_KEYS = ("first_report", "first_resolution")

# The reference_id period label of a one-time bonus: one payment per user, ever.
ONE_TIME_BONUS_PERIOD = "once"


def _pay_badge_bonus(db: Session, user_id: uuid.UUID, badge_key: str) -> None:
    """Pay a badge's one-time bonus. Its reference is fixed per user and badge, so a
    rerun or a race cannot pay it twice. Written straight to the ledger, not through
    award_event, so it does not run the badge check again."""
    points = POINT_VALUES[badge_key]
    reference_id = reference_for_period(badge_key, user_id, ONE_TIME_BONUS_PERIOD)
    if _insert_reward_row(db, user_id, badge_key, points, reference_id, None):
        logger.info("Reward: user %s +%s pts (%s bonus)", user_id, points, badge_key)
    db.commit()


# ── Main public API ───────────────────────────────────────────────────────────


def award_event(
    db: Session,
    user_id: uuid.UUID,
    event: str,
    reference_id: Optional[uuid.UUID] = None,
    note: Optional[str] = None,
) -> None:
    """Award points for a game event and check for newly unlocked badges.

    This function is non-fatal — any exception is logged and swallowed
    so that reward failures never block the main action.

    FIX: HIGH PRIORITY BUG #6 - Concurrent reward isolation
    Points and badge unlocks are now in the same transaction.

    Args:
        db:           SQLAlchemy session (caller must commit after calling this
                      if they want rewards committed in the same transaction,
                      or use a separate commit here — we commit inside).
        user_id:      UUID of the user earning points.
        event:        Event key — must be in POINT_VALUES.
        reference_id: Optional related object UUID (issue, vote, etc.).
        note:         Optional human-readable note stored in the ledger.
    """
    points = POINT_VALUES.get(event)
    if points is None:
        logger.warning(f"Unknown reward event: {event}")
        return

    try:
        # Idempotency is enforced by the database, not by a preceding SELECT.
        #
        # The old check-then-insert had no unique index behind it, so two
        # concurrent requests both saw "no existing row" and both inserted — a
        # double-tapped "resolve" button paid a worker twice and permanently
        # inflated the counts that unlock badges. ON CONFLICT DO NOTHING against
        # uq_reward_event_reference closes that window.
        #
        # Events with reference_id=None are genuinely repeatable and skip the
        # constraint entirely (NULLs do not collide in a Postgres unique index).
        # Callers that must not repeat pass a deterministic reference_id — see
        # reference_for_period below.
        inserted = _insert_reward_row(db, user_id, event, points, reference_id, note)
        db.commit()

        if not inserted:
            logger.debug(
                "Reward already awarded: user %s (%s) for reference %s",
                user_id,
                event,
                reference_id,
            )
            return

        logger.info(f"Reward: user {user_id} +{points} pts ({event})")

    except Exception as e:
        logger.error(
            f"Reward award failed for user {user_id} event {event}: {e}",
            exc_info=True,
            extra={"user_id": str(user_id), "event_type": event},
        )
        try:
            db.rollback()
        except Exception as rollback_err:
            logger.error(f"Rollback also failed: {rollback_err}", exc_info=True)
        return

    # Badges are checked *after* the points are committed, in their own
    # transaction. They used to be checked before the commit, and the badge
    # handler's `db.rollback()` on failure discarded the still-pending
    # RewardTransaction along with it — after which award_event committed an
    # empty transaction and logged "+30 pts" for points that no longer existed.
    #
    # Wrapped, because this function's contract is that it never raises: a
    # reward is a side effect of resolving an issue or casting a vote, and
    # nothing about it should be able to fail the request that triggered it.
    try:
        _check_badge_unlocks(db, user_id, event)
    except Exception as e:
        logger.error(f"Badge check raised for user {user_id} event {event}: {e}", exc_info=True)


# ── Resolutions: paid once each, taken back when undone ──────────────────────
#
# An issue can be resolved, reopened (or disputed and the dispute accepted), and
# resolved again. Each resolution is one "generation" of the issue: generation 0
# uses the issue id as its reference, as every resolution always did, so rows
# already in the ledger keep counting; generation n > 0 uses a derived id. Undoing
# a resolution writes one negative ``resolution_reversed`` row for what that
# generation paid, which moves the user to the next generation. The unique
# (user, event, reference) index makes both the payment and the take-back happen
# at most once, even when two requests race.

RESOLUTION_EVENTS = ("resolve_issue", "fast_resolve", "issue_resolved")
RESOLUTION_REVERSED_EVENT = "resolution_reversed"
_RESOLUTION_NAMESPACE = uuid.UUID("0c7d3f62-5a1e-4b9f-9d2a-7e4c1b8f6a30")


def _resolution_reference(issue_id: uuid.UUID, generation: int) -> uuid.UUID:
    if generation == 0:
        return issue_id
    return uuid.uuid5(_RESOLUTION_NAMESPACE, f"resolution:{issue_id}:{generation}")


def _reversal_reference(issue_id: uuid.UUID, generation: int) -> uuid.UUID:
    return uuid.uuid5(_RESOLUTION_NAMESPACE, f"reversal:{issue_id}:{generation}")


def _resolution_generation(db: Session, user_id: uuid.UUID, issue_id: uuid.UUID) -> int:
    """How many of the user's resolutions of this issue were already taken back."""
    from app.models.reward_model import RewardTransaction

    generation = 0
    while (
        db.query(RewardTransaction.id)
        .filter(
            RewardTransaction.user_id == user_id,
            RewardTransaction.event_type == RESOLUTION_REVERSED_EVENT,
            RewardTransaction.reference_id == _reversal_reference(issue_id, generation),
        )
        .first()
        is not None
    ):
        generation += 1
    return generation


def award_resolution(
    db: Session,
    user_id: uuid.UUID,
    event: str,
    issue_id: uuid.UUID,
    note: Optional[str] = None,
) -> None:
    """Pay ``event`` for the issue's current resolution; at most once per resolution."""
    reference_id = _resolution_reference(issue_id, _resolution_generation(db, user_id, issue_id))
    award_event(db, user_id, event, reference_id=reference_id, note=note)


def reverse_resolution(db: Session, user_id: uuid.UUID, issue_id: uuid.UUID) -> int:
    """Take back what the issue's current resolution paid the user. Commits.

    Returns the points taken back; 0 when that resolution paid nothing or was
    already taken back.
    """
    from app.models.reward_model import RewardTransaction

    generation = _resolution_generation(db, user_id, issue_id)
    paid = (
        db.query(func.sum(RewardTransaction.points))
        .filter(
            RewardTransaction.user_id == user_id,
            RewardTransaction.event_type.in_(RESOLUTION_EVENTS),
            RewardTransaction.reference_id == _resolution_reference(issue_id, generation),
        )
        .scalar()
        or 0
    )
    if paid <= 0:
        return 0
    inserted = cast(
        CursorResult,
        db.execute(
            pg_insert(RewardTransaction.__table__)
            .values(
                id=uuid.uuid4(),
                user_id=user_id,
                points=-paid,
                event_type=RESOLUTION_REVERSED_EVENT,
                reference_id=_reversal_reference(issue_id, generation),
                note=f"-{paid}: the resolution was undone",
            )
            .on_conflict_do_nothing(
                index_elements=["user_id", "event_type", "reference_id"],
                index_where=sa_text("reference_id IS NOT NULL"),
            )
        ),
    ).rowcount
    db.commit()
    if not inserted:
        return 0
    logger.info("Reward: user %s -%s pts (resolution of %s undone)", user_id, paid, issue_id)
    return int(paid)


# ── Badge unlock checks ───────────────────────────────────────────────────────


def _check_badge_unlocks(db: Session, user_id: uuid.UUID, triggered_by_event: str) -> None:
    """After awarding points, check if any new badges should be unlocked.

    **Optimization**: Single grouped query instead of N queries per badge check.
    """
    from app.models.reward_model import RewardTransaction, UserBadge
    from app.models.user_model import User

    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        return

    # Badges already earned (don't re-award)
    earned = {b.badge_key for b in db.query(UserBadge).filter(UserBadge.user_id == user_id).all()}

    # ── OPTIMIZATION: Single query to get all event type counts ──
    from sqlalchemy import func

    event_counts = (
        db.query(
            RewardTransaction.event_type,
            func.count(RewardTransaction.id).label("count"),
            func.sum(RewardTransaction.points).label("total_points"),
        )
        .filter(RewardTransaction.user_id == user_id)
        .group_by(RewardTransaction.event_type)
        .all()
    )

    # Convert to dict for O(1) lookup
    counts = {row[0]: {"count": row[1], "points": row[2] or 0} for row in event_counts}

    def _get_count(event_type: str) -> int:
        """Get count for an event type from pre-fetched counts."""
        return counts.get(event_type, {}).get("count", 0)

    def _get_points_sum(event_type: str) -> int:
        """Get total points for an event type from pre-fetched counts."""
        return counts.get(event_type, {}).get("points", 0)

    def _grant(key: str):
        """Grant a badge, at most once, without racing.

        The in-memory `earned` set is only a fast path. The real guarantee is
        uq_user_badge: two concurrent requests both computing `earned` without
        this key would both have inserted, giving the user a duplicate badge, a
        wrong badge_count on the leaderboard and two "Badge Unlocked" pushes.
        """
        if key in earned:
            return
        stmt = (
            pg_insert(UserBadge.__table__)
            .values(id=uuid.uuid4(), user_id=user_id, badge_key=key)
            .on_conflict_do_nothing(constraint="uq_user_badge")
        )
        inserted = cast(CursorResult, db.execute(stmt)).rowcount
        db.commit()
        earned.add(key)
        if inserted:
            logger.info(f"Badge unlocked: user {user_id} earned '{key}'")
            if key in BADGE_BONUS_KEYS:
                _pay_badge_bonus(db, user_id, key)
            # Send FCM notification for badge
            _notify_badge(db, user, key)

    try:
        # ── Citizen badge checks ──────────────────────────────────────────────
        if user.role in ("citizen",):
            issue_count = _get_count("report_issue")

            if issue_count >= 1:
                _grant("first_report")
            if issue_count >= 10:
                _grant("reporter_10")
            if issue_count >= 50:
                _grant("reporter_50")

            # Verified citizen
            if triggered_by_event == "aadhar_verified":
                _grant("verified_citizen")

            # Community voice: total votes_received >= 250 points (50 votes × 5 pts)
            total_votes = _get_points_sum("vote_received")
            if total_votes >= 250:
                _grant("community_voice")

            # Engaged citizen: rated 10 issues
            rating_count = _get_count("rate_issue")
            if rating_count >= 10:
                _grant("engaged_citizen")

        # ── Worker badge checks ───────────────────────────────────────────────
        elif user.role == "worker":
            # A resolution that was taken back does not count toward a badge.
            resolve_count = _get_count("resolve_issue") - _get_count(RESOLUTION_REVERSED_EVENT)

            if resolve_count >= 1:
                _grant("first_resolution")
            if resolve_count >= 10:
                _grant("resolver_10")
            if resolve_count >= 100:
                _grant("resolver_100")

            # Fast responder: 10 fast_resolve events
            fast_count = _get_count("fast_resolve")
            if fast_count >= 10:
                _grant("fast_responder")

            # Top rated: 20 five-star ratings
            five_star_count = _get_count("five_star_rating")
            if five_star_count >= 20:
                _grant("top_rated")

            # Streak master: 4 weekly_streak events
            streak_count = _get_count("weekly_streak")
            if streak_count >= 4:
                _grant("streak_master")

    except Exception as e:
        # Badges are cosmetic; points are not. This handler must never discard
        # work the caller staged. It used to call db.rollback() on the shared
        # session, which threw away the pending RewardTransaction that
        # award_event had just added — the user lost the points and the log said
        # they got them. award_event now commits points before calling this, so
        # a failure here costs a badge and nothing else.
        logger.error(
            f"Badge check failed for user {user_id}: {e}",
            exc_info=True,
            extra={"user_id": str(user_id)},
        )


# ── Weekly streak checker (called from auto-escalation loop or cron) ─────────


def check_weekly_streaks(db: Session) -> int:
    """Award weekly_streak to workers who finished work this week and rejected nothing.

    Should be called once per week (e.g. Sunday midnight) from a background task.
    Every active worker without a rejection used to be paid, a worker who did no
    work at all included.

    Returns:
        Number of workers awarded the streak bonus.
    """
    from app.constants.enums import UserRole
    from app.constants.issues import FINISHED_ISSUE_STATUSES
    from app.models.issue_model import Issue
    from app.models.user_model import User

    one_week_ago = now_utc() - timedelta(days=7)
    count = 0

    try:
        worked_ids = {
            worker_id
            for (worker_id,) in db.query(Issue.assigned_worker_id)
            .filter(
                Issue.status.in_(FINISHED_ISSUE_STATUSES),
                Issue.is_deleted.is_(False),
                Issue.resolved_at >= one_week_ago,
                Issue.assigned_worker_id.is_not(None),
            )
            .distinct()
        }
        rejected_ids: set[str] = set()
        for (rejected_by_ids,) in db.query(Issue.rejected_by_ids).filter(
            Issue.updated_at >= one_week_ago, Issue.reassignment_count > 0
        ):
            rejected_ids.update(rejected_by_ids or [])

        iso = now_utc().isocalendar()
        active_workers = db.query(User).filter(
            User.role == UserRole.WORKER, User.is_active.is_(True)
        )
        for worker in active_workers:
            if worker.id not in worked_ids or str(worker.id) in rejected_ids:
                continue
            # Keyed to the ISO week so re-running the job cannot pay twice.
            award_event(
                db,
                worker.id,
                "weekly_streak",
                reference_id=reference_for_period(
                    "weekly_streak", worker.id, f"{iso.year}-W{iso.week:02d}"
                ),
                note="Work finished and zero rejections this week: streak bonus",
            )
            count += 1
    except Exception as e:
        logger.error(f"Weekly streak check error: {e}", exc_info=True)

    return count


# ── Level system ──────────────────────────────────────────────────────────────

_LEVELS = [
    (0, 1, "Newcomer"),
    (100, 2, "Active"),
    (300, 3, "Contributor"),
    (600, 4, "Champion"),
    (1000, 5, "Hero"),
    (2000, 6, "Legend"),
]


def points_to_level(points: int) -> tuple[int, str]:
    level, name = 1, "Newcomer"
    for threshold, lvl, lvl_name in _LEVELS:
        if points >= threshold:
            level, name = lvl, lvl_name
    return level, name


def next_level_threshold(current_level: int) -> Optional[int]:
    for threshold, lvl, _ in _LEVELS:
        if lvl == current_level + 1:
            return threshold
    return None  # already at max level


def _notify_badge(db: Session, user, badge_key: str) -> None:
    """Queue a push for a badge unlock (non-fatal); the jobs process sends it."""
    try:
        if not user.fcm_token:
            return
        from app.services.outbox_service import queue_push

        badge = BADGE_DEFINITIONS.get(badge_key, {})
        icon = badge.get("icon", "badge")
        name = badge.get("name", badge_key)
        desc = badge.get("description", "")
        queue_push(db, token=user.fcm_token, title=f"{icon} Badge Unlocked: {name}", body=desc)
    except Exception as e:
        logger.warning(f"Badge FCM push failed: {e}")

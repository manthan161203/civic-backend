"""Send queued announcement push notifications in batches (the outbox)."""

from app.core.logger import get_logger
from app.core.time import now_utc

logger = get_logger("jobs")


def run_announcement_push_pass(db, batch_size: int = 500) -> int:
    """Deliver notifications for announcements that have not been pushed yet.

    Runs in the ``jobs`` service. The POST handler that creates an announcement
    only records it and returns; the fan-out happens here, where taking a while
    is fine and a failure can be retried on the next cycle instead of being
    swallowed behind a 201.

    Args:
        db:         SQLAlchemy session.
        batch_size: Maximum recipients to notify per announcement per cycle.

    Returns:
        Number of announcements dispatched.
    """
    from app.models.announcement import Announcement
    from app.models.user_model import User
    from app.services.notification_service import notify

    pending = (
        db.query(Announcement)
        .filter(Announcement.push_dispatched_at.is_(None))
        .order_by(Announcement.created_at)
        .limit(20)
        .all()
    )
    if not pending:
        return 0

    dispatched = 0
    for ann in pending:
        query = db.query(User).filter(
            User.role == "citizen",
            User.is_active == True,  # noqa: E712
        )
        if ann.scope == "ward" and ann.ward_id:
            query = query.filter(User.ward_id == ann.ward_id)
        elif ann.scope == "taluka" and ann.taluka_id:
            query = query.filter(User.taluka_id == ann.taluka_id)
        elif ann.scope == "district" and ann.district_id:
            query = query.filter(User.district_id == ann.district_id)
        # scope == "state" → every citizen

        sent = 0
        try:
            for citizen in query.limit(batch_size).all():
                notify(
                    db=db,
                    user_id=str(citizen.id),
                    title=ann.title,
                    body=ann.body,
                    notification_type="system",
                    fcm_token=citizen.fcm_token,
                    location_lat=ann.location_lat,
                    location_lng=ann.location_lng,
                )
                sent += 1
        except Exception as e:
            # Leave push_dispatched_at NULL so the next cycle retries it. This
            # is the behaviour the inline version could not offer: it logged a
            # warning and the announcement was never sent to anyone again.
            db.rollback()
            logger.error(
                "Announcement %s push failed after %d recipient(s): %s",
                ann.id,
                sent,
                e,
                exc_info=True,
            )
            continue

        ann.push_dispatched_at = now_utc()
        db.commit()
        dispatched += 1
        logger.info("Announcement %s pushed to %d citizen(s)", ann.id, sent)

    return dispatched

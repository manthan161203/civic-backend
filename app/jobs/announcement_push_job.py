"""Tell every citizen in an announcement's area about it, once, from the jobs process."""

import uuid

from sqlalchemy import false, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.core.logger import get_logger
from app.core.time import now_utc

logger = get_logger("jobs")

# Namespace for the deterministic id of one recipient's announcement notification.
ANNOUNCEMENT_NOTIFICATION_NAMESPACE = uuid.UUID("6f1d3c2a-8b4e-4f7a-9c11-2d5e6a7b8c90")


def run_announcement_push_pass(db, batch_size: int = 500) -> int:
    """Deliver notifications for announcements that have not been pushed yet.

    Runs in the ``jobs`` service. The POST handler that creates an announcement only
    records it and returns; the fan-out happens here, where taking a while is fine and
    a failure can be retried on the next cycle.

    Recipients are read in pages of ``batch_size`` until there are none left. This
    used to read one page of 500 and then mark the announcement sent, so everyone after
    the first 500 was never told. Each recipient's notification has an id derived from
    the announcement and the user, and their push a matching outbox key, so a cycle
    that failed halfway and runs again tells nobody twice.

    Args:
        db:         SQLAlchemy session.
        batch_size: Recipients read and committed per page.

    Returns:
        Number of announcements dispatched.
    """
    from app.core.deps import user_in_area
    from app.models.announcement_model import Announcement
    from app.models.user_model import User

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
        recipients = select(User).where(User.role == "citizen", User.is_active.is_(True))
        # Citizens often have only a ward recorded, so the area is matched through it.
        if ann.scope == "ward" and ann.ward_id:
            recipients = recipients.where(user_in_area(ward_id=ann.ward_id))
        elif ann.scope == "taluka" and ann.taluka_id:
            recipients = recipients.where(user_in_area(taluka_id=ann.taluka_id))
        elif ann.scope == "district" and ann.district_id:
            recipients = recipients.where(user_in_area(district_id=ann.district_id))
        elif ann.scope != "state":
            # A ward, taluka or district announcement with no place reaches nobody. It fell
            # through to "state" and was pushed to every citizen.
            recipients = recipients.where(false())

        sent = 0
        last_user_id = None
        try:
            while True:
                page_query = recipients.order_by(User.id).limit(batch_size)
                if last_user_id is not None:
                    page_query = page_query.where(User.id > last_user_id)
                page = db.scalars(page_query).all()
                if not page:
                    break
                for citizen in page:
                    _notify_recipient(db, ann, citizen)
                db.commit()
                sent += len(page)
                last_user_id = page[-1].id
        except Exception as e:
            # Leave push_dispatched_at NULL so the next cycle retries it; the recipients
            # already told are skipped then, because their rows already exist.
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


def _notify_recipient(db, ann, citizen) -> None:
    """Add one citizen's notification and queue their push; both are skipped if they exist."""
    from app.models.notification_model import Notification
    from app.services.outbox_service import queue_push

    recipient_key = f"announcement:{ann.id}:{citizen.id}"
    db.execute(
        pg_insert(Notification)
        .values(
            id=uuid.uuid5(ANNOUNCEMENT_NOTIFICATION_NAMESPACE, recipient_key),
            user_id=citizen.id,
            title=ann.title,
            body=ann.body,
            type="system",
            location_lat=ann.location_lat,
            location_lng=ann.location_lng,
        )
        .on_conflict_do_nothing(index_elements=["id"])
    )
    if citizen.fcm_token:
        data = {}
        if ann.location_lat is not None and ann.location_lng is not None:
            data = {"location_lat": str(ann.location_lat), "location_lng": str(ann.location_lng)}
        queue_push(
            db,
            token=citizen.fcm_token,
            title=ann.title,
            body=ann.body,
            data=data,
            dedupe_key=recipient_key,
            commit=False,
        )

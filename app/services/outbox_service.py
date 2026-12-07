"""Queue push notifications and SMS in the database, and deliver them from the jobs process.

A request used to call Firebase and MSG91 itself, inside the request and on the event
loop: an SOS near N citizens made N blocking calls before it answered. Now a request
only adds a row to ``outbox_messages`` in its own transaction, so a message exists
exactly when the change that caused it was saved, and the jobs process sends it.

Delivery is at least once. A drainer claims a batch with ``FOR UPDATE SKIP LOCKED``,
marks it ``sending`` and commits, so no transaction stays open during the network
calls and several drainers never take the same row. A message a crashed drainer left
in ``sending`` is claimed again after ``OUTBOX_CLAIM_TIMEOUT``. Failures are retried
with exponential backoff and given up (``dead``) after ``OUTBOX_MAX_ATTEMPTS``.
"""

from datetime import datetime
from typing import Any, Optional, cast

from sqlalchemy import delete, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from app.constants.outbox import (
    OUTBOX_BATCH_SIZE,
    OUTBOX_CLAIM_TIMEOUT,
    OUTBOX_MAX_ATTEMPTS,
    OUTBOX_RETENTION,
    OUTBOX_RETRY_BASE,
    OUTBOX_RETRY_MAX,
    OutboxKind,
    OutboxStatus,
)
from app.core.logger import get_logger
from app.core.time import now_utc
from app.models.outbox_message_model import OutboxMessage

logger = get_logger(__name__)

# The error text stored on a failed message is cut to this length; it is for operators.
LAST_ERROR_MAX_LENGTH = 500


class PushTokenGoneError(Exception):
    """The device token will never work again: the app was removed or the token replaced."""


def _queue(
    db: Session,
    kind: OutboxKind,
    payload: dict[str, Any],
    dedupe_key: Optional[str],
    commit: bool,
) -> None:
    statement = pg_insert(OutboxMessage).values(kind=kind, payload=payload, dedupe_key=dedupe_key)
    if dedupe_key is not None:
        statement = statement.on_conflict_do_nothing(index_elements=["dedupe_key"])
    db.execute(statement)
    if commit:
        db.commit()


def queue_push(
    db: Session,
    *,
    token: str,
    title: str,
    body: str,
    data: Optional[dict[str, str]] = None,
    dedupe_key: Optional[str] = None,
    commit: bool = True,
) -> None:
    """Queue a push to one device. Commits unless ``commit`` is false (the caller commits)."""
    _queue(
        db,
        OutboxKind.PUSH,
        {"token": token, "title": title, "body": body, "data": data or {}},
        dedupe_key,
        commit,
    )


def queue_sms(
    db: Session,
    *,
    phone: str,
    message: str,
    template: Optional[dict[str, Any]] = None,
    dedupe_key: Optional[str] = None,
    commit: bool = True,
) -> None:
    """Queue a text message. Commits unless ``commit`` is false (the caller commits).

    ``template`` carries the language and variables of the DLT-registered template MSG91
    sends; ``message`` is the rendered text, which the console backend logs.
    """
    payload: dict[str, Any] = {"phone": phone, "message": message}
    if template is not None:
        payload["template"] = template
    _queue(db, OutboxKind.SMS, payload, dedupe_key, commit)


def _deliver(message: OutboxMessage) -> bool:
    from app.services import notification_service

    payload = message.payload
    if message.kind == OutboxKind.PUSH:
        return notification_service.deliver_push(
            payload["token"], payload["title"], payload["body"], data=payload.get("data") or None
        )
    if message.kind == OutboxKind.SMS:
        return notification_service.deliver_sms(
            payload["phone"], payload["message"], payload.get("template")
        )
    logger.error("Outbox message %s has an unknown kind %r", message.id, message.kind)
    return False


def _retry_delay(attempts: int):
    return min(OUTBOX_RETRY_BASE * (2 ** (attempts - 1)), OUTBOX_RETRY_MAX)


def _claim_batch(db: Session, now: datetime, batch_size: int) -> list[OutboxMessage]:
    due = (
        select(OutboxMessage.id)
        .where(
            or_(
                (OutboxMessage.status == OutboxStatus.PENDING)
                & (OutboxMessage.next_attempt_at <= now),
                (OutboxMessage.status == OutboxStatus.SENDING)
                & (OutboxMessage.claimed_at < now - OUTBOX_CLAIM_TIMEOUT),
            )
        )
        .order_by(OutboxMessage.created_at)
        .limit(batch_size)
        .with_for_update(skip_locked=True)
    )
    claimed = db.scalars(
        update(OutboxMessage)
        .where(OutboxMessage.id.in_(due.scalar_subquery()))
        .values(status=OutboxStatus.SENDING, claimed_at=now)
        .returning(OutboxMessage)
        .execution_options(populate_existing=True)
    ).all()
    db.commit()
    return list(claimed)


def _forget_push_token(db: Session, token: Optional[str]) -> None:
    """Take a retired device token off every account that holds it."""
    from app.models.user_model import User

    if token:
        db.execute(update(User).where(User.fcm_token == token).values(fcm_token=None))


def drain_outbox(
    db: Session, *, now: Optional[datetime] = None, batch_size: int = OUTBOX_BATCH_SIZE
) -> int:
    """Deliver the messages that are due, and return how many were delivered."""
    now = now or now_utc()
    delivered = 0
    for message in _claim_batch(db, now, batch_size):
        attempts = message.attempts + 1
        try:
            was_delivered = _deliver(message)
            error = None if was_delivered else "the provider refused or failed the message"
        except PushTokenGoneError as token_gone:
            # Retried until the last attempt and the token was never cleared, so every
            # later push to that account was queued, retried and given up again (B23).
            _forget_push_token(db, message.payload.get("token"))
            message.status = OutboxStatus.DEAD
            message.payload = {}
            message.attempts = attempts
            message.last_error = str(token_gone)[:LAST_ERROR_MAX_LENGTH]
            message.claimed_at = None
            db.commit()
            continue
        except Exception as delivery_error:  # A provider SDK may raise anything.
            was_delivered = False
            error = f"{type(delivery_error).__name__}: {delivery_error}"[:LAST_ERROR_MAX_LENGTH]
        if was_delivered:
            message.status = OutboxStatus.SENT
            message.sent_at = now
            # The device token or phone number is not kept once it has been used.
            message.payload = {}
            delivered += 1
        elif attempts >= OUTBOX_MAX_ATTEMPTS:
            message.status = OutboxStatus.DEAD
            logger.error(
                "Outbox message %s (%s) given up after %d attempts",
                message.id,
                message.kind,
                attempts,
            )
        else:
            message.status = OutboxStatus.PENDING
            message.next_attempt_at = now + _retry_delay(attempts)
        message.attempts = attempts
        message.last_error = error
        message.claimed_at = None
        db.commit()
    return delivered


def purge_finished_messages(db: Session, *, now: Optional[datetime] = None) -> int:
    """Delete sent and dead messages older than ``OUTBOX_RETENTION``. Commits."""
    cutoff = (now or now_utc()) - OUTBOX_RETENTION
    removed = cast(
        CursorResult,
        db.execute(
            delete(OutboxMessage).where(
                OutboxMessage.status.in_((OutboxStatus.SENT, OutboxStatus.DEAD)),
                OutboxMessage.created_at < cutoff,
            )
        ),
    ).rowcount
    db.commit()
    return removed

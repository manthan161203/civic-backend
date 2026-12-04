"""Purge expired OTPs and refresh tokens; lapse invitations nobody accepted."""

from datetime import timedelta

from app.core.logger import get_logger
from app.core.time import now_utc

logger = get_logger("jobs")


def run_cleanup_pass(db, now=None) -> dict:
    """Purge expired OTPs and stale refresh tokens; retire lapsed invitations.

    Args:
        db:  SQLAlchemy session.
        now: Override for the current time; defaults to :func:`now_utc`.

    Returns:
        Counts of what was removed, for logging and assertions.
    """
    from app.models.otp_model import OTP
    from app.models.refresh_token_model import RefreshToken
    from app.models.user_model import User

    now = now or now_utc()

    deleted_otps = db.query(OTP).filter(OTP.expires_at < now).delete(synchronize_session=False)
    stale_cutoff = now - timedelta(days=30)
    deleted_tokens = (
        db.query(RefreshToken)
        .filter(
            (RefreshToken.expires_at < now) | (RefreshToken.is_revoked == True),
            RefreshToken.created_at < stale_cutoff,
        )
        .delete(synchronize_session=False)
    )
    if deleted_otps or deleted_tokens:
        db.commit()
        logger.info(f"Cleanup: removed {deleted_otps} expired OTPs, {deleted_tokens} stale tokens")

    # 7-day worker deactivation: pending workers who never changed password
    deadline = now - timedelta(days=7)
    expired_workers = (
        db.query(User)
        .filter(
            User.role == "worker",
            User.is_active == False,
            User.must_change_password == True,
            User.invitation_sent_at != None,
            User.invitation_sent_at < deadline,
        )
        .all()
    )
    if expired_workers:
        for w in expired_workers:
            w.invitation_sent_at = None  # Clear deadline so it doesn't re-trigger
        db.commit()
        logger.info(
            f"Auto-deactivated {len(expired_workers)} worker(s) past 7-day invitation window"
        )

    from app.constants.idempotency import IDEMPOTENCY_KEY_RETENTION
    from app.models.idempotency_key_model import IdempotencyKey
    from app.services.outbox_service import purge_finished_messages

    expired_keys = (
        db.query(IdempotencyKey)
        .filter(IdempotencyKey.created_at < now - IDEMPOTENCY_KEY_RETENTION)
        .delete(synchronize_session=False)
    )
    db.commit()

    purged_messages = purge_finished_messages(db, now=now)
    if purged_messages:
        logger.info(f"Cleanup: removed {purged_messages} delivered or dead outbox messages")

    return {
        "otps": deleted_otps,
        "tokens": deleted_tokens,
        "lapsed_invitations": len(expired_workers),
        "outbox_messages": purged_messages,
        "idempotency_keys": expired_keys,
    }

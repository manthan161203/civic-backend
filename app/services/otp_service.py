"""One-time codes for sign-in, password reset and phone change: issue and consume.

Before this module each of the five OTP endpoints built and checked codes by
hand, and all of them shared the same weaknesses:

- the code was stored in plain text, so a database read was a sign-in;
- a code sent for one purpose worked for another, so a login code sent to a
  phone could reset that account's password;
- there was no attempt limit, so the 10/minute rate limit was the only thing
  between a script and the million possible codes;
- the "is it unused?" check and the "mark it used" write were separate
  statements, so two concurrent requests could both consume one code.

Codes are now stored as an HMAC keyed with ``SECRET_KEY``, scoped to a purpose,
locked after ``MAX_ATTEMPTS`` wrong guesses, and consumed by a single
conditional UPDATE.
"""

import hashlib
import hmac
from datetime import timedelta
from enum import StrEnum
from typing import Optional

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.time import now_utc
from app.models.otp import OTP
from app.services.auth_service import generate_otp

OTP_EXPIRY_MINUTES = 10
OTP_COOLDOWN_SECONDS = 60
# Five wrong guesses out of a million codes is a 0.0005% chance of a lucky hit.
MAX_ATTEMPTS = 5


class OtpPurpose(StrEnum):
    LOGIN = "login"
    PASSWORD_RESET = "password_reset"  # pragma: allowlist secret
    PHONE_CHANGE = "phone_change"
    # The console Aadhaar backend only; the real KYC providers send their own codes.
    AADHAAR = "aadhaar"


class OtpCooldownError(Exception):
    """A code for this phone and purpose was issued less than the cooldown ago."""

    def __init__(self, retry_after_seconds: int):
        super().__init__(f"Retry after {retry_after_seconds} seconds")
        self.retry_after_seconds = retry_after_seconds


def hash_otp_code(phone: str, purpose: OtpPurpose, code: str) -> str:
    """HMAC of the code, bound to the phone and purpose it was issued for."""
    message = f"{phone}:{purpose.value}:{code}".encode()
    return hmac.new(settings.SECRET_KEY.encode(), message, hashlib.sha256).hexdigest()


def issue_otp(
    db: Session, phone: str, purpose: OtpPurpose, *, enforce_cooldown: bool = True
) -> str:
    """Create a code for ``phone`` and ``purpose`` and return it for sending.

    Any earlier unused code for the same phone and purpose stops working, so
    only the newest message the user received is valid. Commits.

    Raises:
        OtpCooldownError: a code was issued less than ``OTP_COOLDOWN_SECONDS`` ago.
    """
    now = now_utc()
    if enforce_cooldown:
        recent = (
            db.query(OTP.created_at)
            .filter(
                OTP.phone == phone,
                OTP.purpose == purpose.value,
                OTP.created_at > now - timedelta(seconds=OTP_COOLDOWN_SECONDS),
            )
            .order_by(OTP.created_at.desc())
            .first()
        )
        if recent is not None:
            elapsed_seconds = (now - recent.created_at).total_seconds()
            raise OtpCooldownError(max(1, int(OTP_COOLDOWN_SECONDS - elapsed_seconds)))

    db.execute(
        update(OTP)
        .where(OTP.phone == phone, OTP.purpose == purpose.value, OTP.is_used.is_(False))
        .values(is_used=True)
    )
    code = generate_otp()
    db.add(
        OTP(
            phone=phone,
            purpose=purpose.value,
            code_hash=hash_otp_code(phone, purpose, code),
            expires_at=now + timedelta(minutes=OTP_EXPIRY_MINUTES),
        )
    )
    db.commit()
    return code


def _find_active_otp(db: Session, phone: str, purpose: OtpPurpose) -> Optional[OTP]:
    return (
        db.query(OTP)
        .filter(
            OTP.phone == phone,
            OTP.purpose == purpose.value,
            OTP.is_used.is_(False),
            OTP.expires_at > now_utc(),
        )
        .order_by(OTP.created_at.desc())
        .first()
    )


def consume_otp(db: Session, phone: str, purpose: OtpPurpose, code: str) -> bool:
    """Check ``code`` and mark it used. True only for the first correct attempt.

    A wrong code counts against the active code; after ``MAX_ATTEMPTS`` it is
    burned and the user must request a new one. The write is committed in both
    cases, so the counter survives the request failing afterwards.
    """
    otp = _find_active_otp(db, phone, purpose)
    if otp is None:
        return False

    if not hmac.compare_digest(str(otp.code_hash), hash_otp_code(phone, purpose, code)):
        attempts = otp.attempt_count + 1
        db.execute(
            update(OTP)
            .where(OTP.id == otp.id)
            .values(attempt_count=OTP.attempt_count + 1, is_used=attempts >= MAX_ATTEMPTS)
        )
        db.commit()
        return False

    # Conditional on is_used still being false: of two concurrent requests with
    # the right code, exactly one updates the row and wins.
    consumed_id = db.execute(
        update(OTP)
        .where(OTP.id == otp.id, OTP.is_used.is_(False))
        .values(is_used=True)
        .returning(OTP.id)
    ).scalar_one_or_none()
    db.commit()
    return consumed_id is not None

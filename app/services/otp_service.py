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
conditional UPDATE. Every write that races another request computes its result
in SQL from the current row, and issuing a code holds a per-phone advisory lock,
so two parallel sends produce one code and one SMS.
"""

import hashlib
import hmac
from datetime import timedelta
from enum import StrEnum
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.time import now_utc
from app.models.otp_model import OTP
from app.repositories.auth_repository import OtpRepository
from app.services.token_service import generate_otp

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


async def issue_otp(
    session: AsyncSession, phone: str, purpose: OtpPurpose, *, enforce_cooldown: bool = True
) -> str:
    """Create a code for ``phone`` and ``purpose`` and return it for sending.

    Any earlier unused code for the same phone and purpose stops working, so
    only the newest message the user received is valid. Commits.

    Raises:
        OtpCooldownError: a code was issued less than ``OTP_COOLDOWN_SECONDS`` ago.
    """
    repository = OtpRepository(session)
    await repository.lock_issuance(phone, purpose.value)
    now = now_utc()
    if enforce_cooldown:
        last_issued_at = await repository.find_latest_issued_at(
            phone, purpose.value, since=now - timedelta(seconds=OTP_COOLDOWN_SECONDS)
        )
        if last_issued_at is not None:
            elapsed_seconds = (now - last_issued_at).total_seconds()
            raise OtpCooldownError(max(1, int(OTP_COOLDOWN_SECONDS - elapsed_seconds)))

    await repository.retire_unused(phone, purpose.value)
    code = generate_otp()
    session.add(
        OTP(
            phone=phone,
            purpose=purpose.value,
            code_hash=hash_otp_code(phone, purpose, code),
            expires_at=now + timedelta(minutes=OTP_EXPIRY_MINUTES),
        )
    )
    await session.commit()
    return code


async def _find_matching_otp(
    session: AsyncSession, phone: str, purpose: OtpPurpose, code: str
) -> Optional[OTP]:
    """The active code when ``code`` matches it. A wrong guess is counted (and the code
    burned on the last one allowed) and committed, so the counter survives a failure later."""
    repository = OtpRepository(session)
    otp = await repository.find_active(phone, purpose.value, max_attempts=MAX_ATTEMPTS)
    if otp is None:
        return None
    if not hmac.compare_digest(otp.code_hash, hash_otp_code(phone, purpose, code)):
        await repository.record_wrong_guess(otp.id, max_attempts=MAX_ATTEMPTS)
        await session.commit()
        return None
    return otp


async def is_otp_correct(session: AsyncSession, phone: str, purpose: OtpPurpose, code: str) -> bool:
    """Check ``code`` without using it up, for a screen that confirms the code before the
    step that consumes it (the reset-password form).

    A wrong code counts toward ``MAX_ATTEMPTS`` exactly as in ``consume_otp``, so checking
    first gives no extra guesses: the five guesses are shared by both calls.
    """
    return await _find_matching_otp(session, phone, purpose, code) is not None


async def consume_otp(session: AsyncSession, phone: str, purpose: OtpPurpose, code: str) -> bool:
    """Check ``code`` and mark it used. True only for the first correct attempt.

    A wrong code counts against the active code; after ``MAX_ATTEMPTS`` it is
    burned and the user must request a new one. The write is committed in both
    cases, so the counter survives the request failing afterwards.
    """
    repository = OtpRepository(session)
    otp = await _find_matching_otp(session, phone, purpose, code)
    if otp is None:
        return False

    # Conditional on is_used still being false: of two concurrent requests with
    # the right code, exactly one updates the row and wins.
    was_consumed = await repository.consume_if_unused(otp.id, max_attempts=MAX_ATTEMPTS)
    await session.commit()
    return was_consumed

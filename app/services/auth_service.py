"""Signing in and staying signed in: phone codes, passwords, Google, Aadhaar, refresh and logout.

Every flow that ends signed in returns a ``TokenResponse``. Owns the transaction
for every write. The messages in the exceptions are shown to users as they are,
so they never include provider errors, codes or tokens.
"""

import asyncio
import re
import uuid
from dataclasses import dataclass
from typing import Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import UserRole
from app.core.database import flush_or_conflict
from app.core.exceptions import (
    AuthenticationError,
    ConflictError,
    ForbiddenError,
    InvalidRequestError,
    ServiceUnavailableError,
    TooManyRequestsError,
)
from app.core.logger import get_logger
from app.core.security import hash_password, password_needs_rehash, verify_password
from app.core.time import now_utc
from app.models.user_model import User
from app.repositories.user_repository import UserRepository
from app.schemas.auth_schemas import RegisterRequest, TokenResponse, UserResponse
from app.services.otp_delivery_service import (
    NoEmailForCodeError,
    deliver_code,
    is_email_proven_by_code,
    plan_code_delivery,
)
from app.services.otp_service import (
    OtpCooldownError,
    OtpPurpose,
    consume_otp,
    is_otp_correct,
    issue_otp,
)
from app.services.token_service import (
    TokenPair,
    claim_refresh_token,
    is_stolen_refresh_token,
    end_all_sessions,
    issue_token_pair,
    revoke_refresh_token,
)

logger = get_logger(__name__)

DEFAULT_COUNTRY_CODE = "+91"
PHONE_IDENTIFIER_PATTERN = re.compile(r"^\+?[1-9]\d{9,14}$")

INVALID_CODE_MESSAGE = "Invalid or expired OTP"
DEACTIVATED_MESSAGE = "Account is deactivated"
INVALID_CREDENTIALS_MESSAGE = "Invalid credentials"
SMS_FAILED_MESSAGE = "Failed to send OTP via SMS. Please try again."
EMAIL_FAILED_MESSAGE = "Failed to send the code by email. Please try again."
GOOGLE_FAILED_MESSAGE = "Google sign-in failed. Please try again."
GOOGLE_NO_ACCOUNT_MESSAGE = "No Civic account uses this Google account."
GOOGLE_EMAIL_UNPROVEN_MESSAGE = (
    "An account already uses this email address, but it has not been confirmed. Sign in with "
    "your phone number or password instead."
)
GOOGLE_OTHER_ACCOUNT_MESSAGE = (
    "This email address belongs to an account that signs in with a different Google account."
)


@dataclass(frozen=True)
class SentCode:
    """A code that went out: the code itself (echoed only in development) and the message that
    tells the user where to look for it (their phone, their email, or both)."""

    code: str
    message: str


# ── Helpers ───────────────────────────────────────────────────────────────────


def normalize_phone(phone: str) -> str:
    """``9876543210`` and ``+919876543210`` are the same account."""
    phone = phone.strip()
    return phone if phone.startswith("+") else DEFAULT_COUNTRY_CODE + phone


def is_phone_identifier(identifier: str) -> bool:
    return PHONE_IDENTIFIER_PATTERN.match(identifier) is not None


async def hash_password_off_loop(password: str) -> str:
    """bcrypt is deliberately slow; it runs in a thread so the event loop keeps serving."""
    return await asyncio.to_thread(hash_password, password)


async def is_password_correct(password: str, password_hash: str) -> bool:
    return await asyncio.to_thread(verify_password, password, password_hash)


def is_pending_worker_invitation(user: User) -> bool:
    """A worker who was invited and has not signed in yet; signing in activates them.

    ``invitation_sent_at`` is what makes this safe: it is set when the invitation
    goes out and cleared on the first password change and on deactivation, so a
    deactivated worker cannot sign back in and flip their own account active.
    """
    return (
        user.role == UserRole.WORKER
        and user.must_change_password
        and user.invitation_sent_at is not None
    )


def _mark_email_proven_by_code(user: User, purpose: OtpPurpose) -> None:
    """A code that went only to the account's email shows the user reads that address."""
    if user.email and is_email_proven_by_code(purpose):
        user.email_verified_at = now_utc()


def _ensure_can_sign_in(user: User) -> None:
    """Activate a pending worker; refuse any other inactive account."""
    if user.is_active:
        return
    if is_pending_worker_invitation(user):
        user.is_active = True
        logger.info("Activated pending worker %s on first sign-in", user.id)
        return
    logger.warning("Sign-in attempt on deactivated account %s", user.id)
    raise ForbiddenError(DEACTIVATED_MESSAGE)


async def _finish_sign_in(
    session: AsyncSession, user: User, *, method: str, include_must_change_password: bool = True
) -> TokenResponse:
    """Issue tokens, commit everything the flow changed, and build the response."""
    # A new user's row must exist before the refresh token that points at it;
    # with no ORM relationship between them, nothing else orders the inserts.
    await session.flush()
    tokens: TokenPair = issue_token_pair(session, user.id)
    await session.commit()
    await session.refresh(user)
    logger.info("User %s signed in via %s", user.id, method)
    return TokenResponse(
        access_token=tokens.access_token,
        refresh_token=tokens.refresh_token,
        user=UserResponse.model_validate(user),
        must_change_password=user.must_change_password if include_must_change_password else False,
    )


async def send_phone_code(session: AsyncSession, phone: str, purpose: OtpPurpose) -> SentCode:
    """Issue a code and send it where OTP_DELIVERY says (SMS, the account's email, or both).

    Raises 429 inside the cooldown and 503 when no channel took the code. Where the code can
    go is settled first (``plan_code_delivery`` raises 400 or 503 when nowhere), so such a
    request stores no code and starts no cooldown.
    """
    delivery = await plan_code_delivery(session, phone, purpose)
    try:
        code = await issue_otp(session, phone, purpose)
    except OtpCooldownError as cooldown:
        raise TooManyRequestsError(
            f"Please wait {cooldown.retry_after_seconds} seconds before requesting another OTP.",
            cooldown.retry_after_seconds,
        ) from cooldown
    if not await deliver_code(delivery, code, purpose):
        logger.error("Delivery failed for a %s code", purpose.value)
        raise ServiceUnavailableError(
            SMS_FAILED_MESSAGE if delivery.phone else EMAIL_FAILED_MESSAGE
        )
    return SentCode(code=code, message=delivery.sent_message)


# ── Phone code ────────────────────────────────────────────────────────────────


async def send_sign_in_code(session: AsyncSession, phone: str) -> SentCode:
    """Send a sign-in code for ``phone``; the route echoes the code only in development."""
    return await send_phone_code(session, phone, OtpPurpose.LOGIN)


async def sign_in_with_code(session: AsyncSession, phone: str, code: str) -> TokenResponse:
    """Check the code; sign in, creating a citizen account on first use."""
    if not await consume_otp(session, phone, OtpPurpose.LOGIN, code):
        logger.warning("Wrong or expired sign-in code")
        raise InvalidRequestError(INVALID_CODE_MESSAGE)
    user = await UserRepository(session).find_by_phone(phone)
    if user is None:
        # is_active explicitly: the column default only applies on insert.
        user = User(id=uuid.uuid4(), phone=phone, is_active=True)
        session.add(user)
        logger.info("New account created by phone sign-in (user_id=%s)", user.id)
    else:
        _ensure_can_sign_in(user)
        _mark_email_proven_by_code(user, OtpPurpose.LOGIN)
    return await _finish_sign_in(session, user, method="phone code")


async def is_phone_registered(session: AsyncSession, phone: str) -> bool:
    return await UserRepository(session).is_phone_taken(normalize_phone(phone))


# ── Password ──────────────────────────────────────────────────────────────────


async def register_citizen(session: AsyncSession, request: RegisterRequest) -> None:
    """Create a citizen with a password. They sign in afterwards with a phone code."""
    repository = UserRepository(session)
    phone = normalize_phone(request.phone)
    email = request.email.strip()
    if await repository.is_phone_taken(phone):
        raise ConflictError("Phone number already registered")
    if await repository.is_email_taken(email):
        raise ConflictError("Email address already registered")
    session.add(
        User(
            id=uuid.uuid4(),
            phone=phone,
            name=request.name.strip(),
            email=email,
            password_hash=await hash_password_off_loop(request.password),
            role=UserRole.CITIZEN,
        )
    )
    await flush_or_conflict(session, "Phone number or email address already registered")
    await session.commit()
    logger.info("New citizen registered with a password")


async def _find_by_identifier(session: AsyncSession, identifier: str) -> Optional[User]:
    """A phone number or an email address, whichever the user typed."""
    repository = UserRepository(session)
    identifier = identifier.strip()
    if is_phone_identifier(identifier):
        return await repository.find_by_phone(normalize_phone(identifier))
    return await repository.find_by_email(identifier)


async def sign_in_with_password(
    session: AsyncSession, identifier: str, password: str
) -> TokenResponse:
    user = await _find_by_identifier(session, identifier)
    if user is None:
        raise AuthenticationError(INVALID_CREDENTIALS_MESSAGE)
    if not user.password_hash:
        raise InvalidRequestError("This account uses OTP login. Please use the OTP tab.")
    if not await is_password_correct(password, user.password_hash):
        logger.warning("Wrong password for user %s", user.id)
        raise AuthenticationError(INVALID_CREDENTIALS_MESSAGE)
    _ensure_can_sign_in(user)
    if password_needs_rehash(user.password_hash):
        # A hash passlib made with its own parameters: redone now, while the password is known.
        user.password_hash = await hash_password_off_loop(password)
    return await _finish_sign_in(session, user, method="password")


async def request_password_reset(session: AsyncSession, identifier: str) -> None:
    """Text a reset code if the account exists. Never says whether it does.

    Inside the cooldown nothing is sent and nothing is raised: a 429 for a known
    phone and a 200 for an unknown one would reveal which accounts exist.
    """
    try:
        user = await _find_by_identifier(session, identifier)
        if user is None or not user.phone:
            return
        delivery = await plan_code_delivery(session, user.phone, OtpPurpose.PASSWORD_RESET)
        code = await issue_otp(session, user.phone, OtpPurpose.PASSWORD_RESET)
        if not await deliver_code(delivery, code, OtpPurpose.PASSWORD_RESET):
            logger.error("Delivery failed for a password-reset code (user %s)", user.id)
    except (OtpCooldownError, NoEmailForCodeError):
        # No email on the account while codes go by email: nothing to send, and the same
        # generic answer as for an unknown account.
        return
    except Exception:
        # Still a generic success to the caller; the failure is in the log.
        logger.exception("Password-reset request failed")


async def verify_reset_code(session: AsyncSession, phone: str, code: str) -> None:
    """Confirm a reset code before the new password is typed; the code stays usable.

    A wrong code counts toward the same five guesses as ``reset_password``. Raises 400 for a
    wrong, expired or burned code, the same answer for a number with no account.
    """
    if not await is_otp_correct(session, normalize_phone(phone), OtpPurpose.PASSWORD_RESET, code):
        raise InvalidRequestError(INVALID_CODE_MESSAGE)


async def reset_password(
    session: AsyncSession, phone: str, code: str, new_password: str
) -> TokenResponse:
    """Set a new password with a reset code, end every other session, and sign in.

    Ending the other sessions is the point: the user is very likely here because
    someone else has their credentials.
    """
    phone = normalize_phone(phone)
    # Only a code sent by forgot-password works; a sign-in code does not.
    if not await consume_otp(session, phone, OtpPurpose.PASSWORD_RESET, code):
        raise InvalidRequestError(INVALID_CODE_MESSAGE)
    user = await UserRepository(session).find_by_phone(phone)
    if user is None:
        # A reset code is only sent to an existing account, so this is an
        # account deleted in between; same answer as a wrong code.
        raise InvalidRequestError(INVALID_CODE_MESSAGE)
    user.password_hash = await hash_password_off_loop(new_password)
    user.must_change_password = False
    user.invitation_sent_at = None
    _mark_email_proven_by_code(user, OtpPurpose.PASSWORD_RESET)
    await end_all_sessions(session, user.id)
    return await _finish_sign_in(
        session, user, method="password reset", include_must_change_password=False
    )


async def change_password(
    session: AsyncSession, user: User, current_password: Optional[str], new_password: str
) -> TokenResponse:
    """Change (or set a first) password, end every other session, and sign this one in again.

    No current password is asked for from a worker on their first sign-in
    (``must_change_password``), nor from an account that has none yet (it signs in by code or
    Google); the caller is already signed in. Every session ends, then a fresh pair is
    issued for this one: the app stays signed in, and only other devices are signed out.
    """
    if not user.must_change_password and user.password_hash:
        if not current_password or not await is_password_correct(
            current_password, user.password_hash
        ):
            logger.warning("Wrong current password for user %s", user.id)
            raise InvalidRequestError("Current password is incorrect")
    is_first_password = not user.password_hash
    user.password_hash = await hash_password_off_loop(new_password)
    user.must_change_password = False
    user.invitation_sent_at = None
    await end_all_sessions(session, user.id)
    logger.info(
        "User %s %s their password; every other session ended",
        user.id,
        "set" if is_first_password else "changed",
    )
    return await _finish_sign_in(
        session, user, method="password change", include_must_change_password=False
    )


# ── Tokens ────────────────────────────────────────────────────────────────────


async def refresh_session(session: AsyncSession, refresh_token: str) -> TokenResponse:
    """Rotate: the presented refresh token is revoked and a new pair issued, atomically."""
    user_id = await claim_refresh_token(session, refresh_token)
    if user_id is None:
        stolen_from = await is_stolen_refresh_token(session, refresh_token)
        if stolen_from is not None:
            # Whoever copied the token and the user now share nothing: every session ends.
            await end_all_sessions(session, stolen_from)
            await session.commit()
            logger.warning(
                "Refresh token reused after rotation; ended every session of %s", stolen_from
            )
        raise AuthenticationError("Invalid or expired refresh token")
    user = await UserRepository(session).find_active_by_id(user_id)
    if user is None:
        await session.rollback()
        raise AuthenticationError("User not found or inactive")
    return await _finish_sign_in(
        session, user, method="refresh", include_must_change_password=False
    )


async def sign_out(session: AsyncSession, refresh_token: str) -> None:
    """Revoke one refresh token and stop pushes to the device. The access token runs out
    on its own.

    The device token stayed on the account, so after a sign-out the phone kept getting
    the account's pushes, and on a shared phone the next person read them (B23).
    """
    user_id = await revoke_refresh_token(session, refresh_token)
    if user_id is not None:
        await UserRepository(session).clear_push_token(user_id)
    await session.commit()


# ── Google ────────────────────────────────────────────────────────────────────


async def sign_in_with_google(
    session: AsyncSession, id_token: str, *, create_account: bool = True
) -> TokenResponse:
    """Sign in with a Google ID token: by Google id, else by a confirmed email, else a new account.

    An existing account is joined by email only when Civic has confirmed that address
    (``email_verified_at``). A user can type any address on their own profile, so linking on
    an unconfirmed one let whoever saved someone's address first receive their Google
    sign-ins. With ``create_account`` false (the admin console) an unknown Google account is
    refused instead of becoming a new citizen.
    """
    from app.integrations.google_auth.google_auth_client import verify_google_id_token

    try:
        # The Google client library makes a blocking HTTP call.
        google_account = await asyncio.to_thread(verify_google_id_token, id_token)
    except ValueError as error:
        # Never the error text: it carries token fragments and client ids.
        logger.warning("Google sign-in rejected")
        raise AuthenticationError(GOOGLE_FAILED_MESSAGE) from error

    repository = UserRepository(session)
    google_id = google_account["google_id"]
    # An unverified email proves nothing about who owns it, so it is neither
    # used to link to an existing account nor stored on a new one.
    email = google_account.get("email") if google_account.get("email_verified") else None

    user = await repository.find_by_google_id(google_id)
    if user is None and email:
        user = await repository.find_by_email(email)
        if user is not None:
            if user.email_verified_at is None:
                raise ConflictError(GOOGLE_EMAIL_UNPROVEN_MESSAGE)
            if user.google_id is not None:
                raise ConflictError(GOOGLE_OTHER_ACCOUNT_MESSAGE)
            user.google_id = google_id
            logger.info("Linked a Google account to existing user %s", user.id)
    if user is None:
        if not create_account:
            raise AuthenticationError(GOOGLE_NO_ACCOUNT_MESSAGE)
        user = User(
            id=uuid.uuid4(),
            google_id=google_id,
            email=email,
            # Google vouched for the address, so it counts as confirmed.
            email_verified_at=now_utc() if email else None,
            name=google_account.get("name"),
            is_active=True,
        )
        session.add(user)
        try:
            await session.flush()
        except IntegrityError:
            # A concurrent request created this Google user first.
            await session.rollback()
            user = await repository.find_by_google_id(google_id)
            if user is None:
                raise
    _ensure_can_sign_in(user)
    return await _finish_sign_in(session, user, method="Google")


# ── Aadhaar ───────────────────────────────────────────────────────────────────


async def send_aadhaar_code(session: AsyncSession, aadhaar_number: str) -> dict:
    """Ask the KYC provider to text a code to the Aadhaar-linked mobile."""
    from app.services.aadhar_service import (
        AadhaarNumberRejectedError,
        send_aadhar_otp,
        validate_aadhar_format,
    )

    if not validate_aadhar_format(aadhaar_number):
        raise InvalidRequestError("Invalid Aadhaar number format")
    try:
        return await send_aadhar_otp(aadhaar_number, session)
    except AadhaarNumberRejectedError as error:
        # Before this, the provider's rejection escaped as an unhandled 500.
        raise InvalidRequestError(
            "A code cannot be sent for this Aadhaar number. Check the number and try again."
        ) from error
    except RuntimeError as error:
        logger.warning("Aadhaar KYC provider error: %s", error)
        raise ServiceUnavailableError(
            "Aadhaar verification is temporarily unavailable. Please try again."
        ) from error


async def sign_in_with_aadhaar(
    session: AsyncSession, aadhaar_number: str, code: str, transaction_id: str
) -> TokenResponse:
    """Verify the Aadhaar code and sign in; first verification earns a one-time reward.

    Only the SHA-256 of the Aadhaar number is stored, never the number.
    """
    from app.services.aadhar_service import hash_aadhar, verify_aadhar_otp
    from app.services.rewards_service import award_event

    try:
        verified = await verify_aadhar_otp(aadhaar_number, code, transaction_id, session)
    except RuntimeError as error:
        logger.warning("Aadhaar KYC provider error: %s", error)
        raise ServiceUnavailableError(
            "Aadhaar verification is temporarily unavailable. Please try again."
        ) from error
    if not verified:
        raise InvalidRequestError("Invalid or expired Aadhaar OTP")

    aadhar_hash = hash_aadhar(aadhaar_number)
    user = await UserRepository(session).find_by_aadhar_hash(aadhar_hash)
    is_first_verification = user is None or not user.aadhar_verified
    if user is None:
        user = User(id=uuid.uuid4(), aadhar_hash=aadhar_hash, aadhar_verified=True, is_active=True)
        session.add(user)
        logger.info("New account created by Aadhaar sign-in (user_id=%s)", user.id)
    else:
        user.aadhar_verified = True
    _ensure_can_sign_in(user)
    response = await _finish_sign_in(session, user, method="Aadhaar")

    if is_first_verification:
        user_id = user.id
        try:
            # The rewards service is still sync; run_sync lends it this session's
            # connection. reference_id = the user, so it is awarded once per lifetime.
            await session.run_sync(
                lambda sync_session: award_event(
                    sync_session,
                    user_id,
                    "aadhar_verified",
                    reference_id=user_id,
                    note="Aadhaar KYC completed",
                )
            )
        except Exception:
            logger.exception("Aadhaar verification reward failed for user %s", user_id)
    return response

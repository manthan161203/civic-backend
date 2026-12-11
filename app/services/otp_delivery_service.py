"""Where a one-time code goes, and sending it there.

``OTP_DELIVERY`` picks the channel: ``"sms"`` texts the phone (MSG91, or the console);
``"email"`` sends it to the email address on the account, while SMS sender registration (DLT)
is pending; ``"both"`` does both, and the code counts as sent if either reached the user.

A phone-number change is the exception: its code proves the user holds the new number, which
an email cannot, so it always goes by SMS and is refused when SMS is not in use.

The plan is made before the code is issued, so a request that cannot be delivered anywhere
neither stores a code nor starts the resend cooldown.
"""

from dataclasses import dataclass
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.auth import NO_EMAIL_FOR_CODE_CODE, PHONE_CHANGE_UNAVAILABLE_CODE
from app.core.config import settings
from app.core.exceptions import InvalidRequestError, ServiceUnavailableError
from app.core.logger import get_logger
from app.repositories.user_repository import UserRepository
from app.services import email_service
from app.services.otp_service import OtpPurpose
from app.services.sms_service import send_otp
from app.utils.email_masking import mask_email

logger = get_logger("otp_delivery")

SMS_SENT_MESSAGE = "OTP sent successfully"
NO_EMAIL_FOR_CODE_MESSAGE = (
    "Sign-in codes are sent by email for now, and this number has no email address on its "
    "account. Create an account with your email address, or sign in with your password."
)
PHONE_CHANGE_NEEDS_SMS_MESSAGE = (
    "Changing your phone number needs a text message to the new number, which is not set up "
    "yet. Please try again later."
)


@dataclass(frozen=True)
class CodeDelivery:
    """The channels one code goes to; at least one is set."""

    phone: Optional[str]
    email: Optional[str]

    @property
    def sent_message(self) -> str:
        """What the API tells the user, so the app can say where to look."""
        if self.email and not self.phone:
            return f"OTP sent to your email {mask_email(self.email)}"
        if self.email:
            return f"OTP sent by SMS and to your email {mask_email(self.email)}"
        return SMS_SENT_MESSAGE


class NoEmailForCodeError(InvalidRequestError):
    """Codes go by email only, and the phone number's account has no email address."""

    def __init__(self) -> None:
        super().__init__(NO_EMAIL_FOR_CODE_MESSAGE, code=NO_EMAIL_FOR_CODE_CODE)


def are_codes_email_only() -> bool:
    """Whether sign-in and reset codes go only to the account's email, so an account needs an
    email address to sign in with a code."""
    return settings.OTP_DELIVERY == "email"


def is_phone_change_available() -> bool:
    """Whether a phone-number change can send its code: only by SMS, so not while codes go
    by email only. ``GET /api/v1/meta`` tells the apps, so they can hide the option."""
    return not are_codes_email_only()


async def plan_code_delivery(
    session: AsyncSession, phone: str, purpose: OtpPurpose
) -> CodeDelivery:
    """Decide where the code for ``phone`` goes, before it is issued.

    Raises:
        ServiceUnavailableError: a phone-number change while codes go by email only.
        NoEmailForCodeError: codes go by email only and the account has no email (or the number
            has no account yet).
    """
    channel = settings.OTP_DELIVERY
    if purpose == OtpPurpose.PHONE_CHANGE:
        if not is_phone_change_available():
            raise ServiceUnavailableError(
                PHONE_CHANGE_NEEDS_SMS_MESSAGE, code=PHONE_CHANGE_UNAVAILABLE_CODE
            )
        return CodeDelivery(phone=phone, email=None)

    email: Optional[str] = None
    if channel in ("email", "both"):
        user = await UserRepository(session).find_by_phone(phone)
        email = user.email.strip() if user and user.email and user.email.strip() else None
    if channel == "email" and email is None:
        raise NoEmailForCodeError()
    return CodeDelivery(phone=phone if channel in ("sms", "both") else None, email=email)


def is_email_proven_by_code(purpose: OtpPurpose) -> bool:
    """True when a used code of this purpose shows the user reads the account's email.

    Only with ``OTP_DELIVERY=email``: in ``both`` the code also went by SMS, so whoever
    typed it may have read it from the phone.
    """
    return settings.OTP_DELIVERY == "email" and purpose in (
        OtpPurpose.LOGIN,
        OtpPurpose.PASSWORD_RESET,
    )


async def deliver_code(delivery: CodeDelivery, code: str, purpose: OtpPurpose) -> bool:
    """Send the code on every planned channel; True if at least one of them took it."""
    was_sent = False
    if delivery.phone:
        was_sent = await send_otp(delivery.phone, code)
    if delivery.email:
        was_emailed = await email_service.send_one_time_code(delivery.email, code, purpose)
        if not was_emailed:
            logger.error("Email delivery failed for a %s code", purpose.value)
        was_sent = was_emailed or was_sent
    return was_sent

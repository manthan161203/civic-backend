"""
SMS Service — OTP Delivery via MSG91
=====================================
Sends OTP messages to phone numbers using the MSG91 API.

With ``SMS_BACKEND="console"`` the OTP is logged instead of sent. That is the
only way an OTP is ever "delivered" without MSG91 — a missing or broken MSG91
configuration is reported as a failure, never as a success.

Phone numbers are masked in every log line (CLAUDE.md §7).
"""

import httpx

from app.core.config import settings
from app.core.logger import get_logger
from app.services.otp_service import OTP_EXPIRY_MINUTES
from app.utils.phone_masking import mask_phone

logger = get_logger("sms")

MSG91_OTP_URL = "https://control.msg91.com/api/v5/otp"
MSG91_TIMEOUT_SECONDS = 10


async def send_otp(phone: str, code: str) -> bool:
    """Send a 6-digit OTP to the given phone number.

    Uses MSG91's OTP API with the DLT-approved template ``MSG91_TEMPLATE_ID``, or logs the
    code when ``SMS_BACKEND="console"``.

    Args:
        phone: Phone number with country code (e.g. ``"+919876543210"``).
        code:  6-digit OTP code to send.

    Returns:
        True if the OTP was sent (or logged by the console backend), False on
        failure. The caller turns False into a 503 — see ``auth_service``.
    """
    if settings.SMS_BACKEND == "console":
        # The console backend exists to hand a developer the code; production refuses it.
        logger.warning("[console] OTP for %s: %s", mask_phone(phone), code)
        return True

    # Previously this fell back to `return True` when the key was missing, so
    # /auth/send-otp answered "OTP sent successfully" while sending nothing —
    # locking every user out with no error surfaced anywhere.
    if not settings.MSG91_API_KEY or not settings.MSG91_TEMPLATE_ID:
        logger.error(
            "MSG91 is not configured (API key and/or template ID missing) — cannot send OTP to %s",
            mask_phone(phone),
        )
        return False

    headers = {
        "authkey": settings.MSG91_API_KEY,
        "accept": "application/json",
        "content-type": "application/json",
    }
    payload = {
        "template_id": settings.MSG91_TEMPLATE_ID,
        # MSG91 expects the number with its country code and no "+".
        "mobile": phone.lstrip("+"),
        "otp": code,
        "otp_expiry": OTP_EXPIRY_MINUTES,
    }

    try:
        async with httpx.AsyncClient(timeout=MSG91_TIMEOUT_SECONDS) as client:
            response = await client.post(MSG91_OTP_URL, json=payload, headers=headers)
        response_body = response.json()
    except httpx.TimeoutException:
        logger.error("MSG91 request timed out for %s", mask_phone(phone))
        return False
    except httpx.HTTPError:
        logger.error("Could not reach MSG91 for %s", mask_phone(phone), exc_info=True)
        return False
    except ValueError:
        # MSG91 answered with something other than JSON (an outage page, a proxy error).
        logger.error("MSG91 answered with a body that is not JSON for %s", mask_phone(phone))
        return False

    if response.status_code == 200 and response_body.get("type") == "success":
        logger.info("OTP sent via MSG91 to %s", mask_phone(phone))
        return True
    logger.error(
        "MSG91 refused the OTP for %s: status=%s, message=%s",
        mask_phone(phone),
        response.status_code,
        response_body.get("message"),
    )
    return False

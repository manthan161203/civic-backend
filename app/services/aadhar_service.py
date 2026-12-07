"""
Aadhaar OTP Authentication Service
====================================
Authenticates users via Aadhaar-linked mobile OTP using third-party KYC providers.

The provider is chosen by ``AADHAAR_BACKEND`` in ``.env``:
  - **surepass** — https://surepass.io (pay-per-use, no enterprise contract needed)
  - **idfy**      — https://idfy.com (enterprise, requires account-id)
  - **console**   — fully mocked, no real API calls (see below)

Privacy note:
  Aadhaar numbers are **never stored in plaintext**. Only a SHA-256 hash is
  persisted in the database, making the stored value non-reversible. Provider
  response bodies are never logged: they can carry the holder's name, address
  and photo.

Authentication flow:
  1. ``POST /api/v1/auth/aadhaar/send-otp``
       → Validate Aadhaar format
       → Call KYC provider → OTP sent to Aadhaar-linked mobile
       → Returns ``client_id`` / ``txn_id`` (required in step 2), signed so it
         only works with the Aadhaar number it was issued for

  2. ``POST /api/v1/auth/aadhaar/verify``
       → Check the transaction belongs to the Aadhaar number sent
       → Submit OTP + provider transaction to the KYC provider
       → On success: create/login user with hashed Aadhaar

Required ``.env`` keys for a real provider:
  ``AADHAAR_BACKEND``       = surepass or idfy
  ``AADHAR_KYC_API_KEY``    = provider API token
  ``AADHAR_KYC_URL``        = provider base URL
  ``AADHAR_KYC_ACCOUNT_ID`` = (IDfy only) account identifier

AADHAAR_BACKEND="console":
  Fully mocked — no real API calls, OTP printed to console and returned in the
  response when ``OTP_ECHO_IN_RESPONSE`` is on. Rejected in production by
  ``validate_settings()``.
"""

import hashlib
import hmac
import re
import uuid as _uuid
from typing import Any, Optional

import httpx

from app.core.config import settings
from app.core.logger import get_logger

logger = get_logger("aadhar")

_AADHAR_PREFIX = "aadhar:"
_PROVIDER_TIMEOUT_SECONDS = 20
_TRANSACTION_SEPARATOR = "."

# Statuses that mean the provider or our account with it is failing, not that
# the user typed a wrong code. These become a 503 instead of "invalid OTP".
_PROVIDER_FAULT_STATUSES = frozenset({401, 402, 403, 429})


class AadhaarNumberRejectedError(ValueError):
    """The provider says this Aadhaar number cannot receive a code."""


# ── Helpers ───────────────────────────────────────────────────────────────────


def hash_aadhar(aadhaar_number: str) -> str:
    """Compute SHA-256 hash of an Aadhaar number for safe storage.

    The plaintext Aadhaar is never stored — only this hash is saved to the DB.

    Args:
        aadhaar_number: 12-digit Aadhaar number string.

    Returns:
        Hex-encoded SHA-256 digest.
    """
    return hashlib.sha256(aadhaar_number.encode()).hexdigest()


def validate_aadhar_format(aadhaar_number: str) -> bool:
    """Validate the basic format of an Aadhaar number.

    Rules: exactly 12 digits, first digit must be 2-9 (UIDAI specification).

    Args:
        aadhaar_number: String to validate.

    Returns:
        True if valid, False otherwise.
    """
    return bool(re.match(r"^[2-9]\d{11}$", aadhaar_number))


def _masked(aadhaar_number: str) -> str:
    """Return a masked Aadhaar number for safe logging (shows only last 4 digits).

    Args:
        aadhaar_number: Full 12-digit Aadhaar number.

    Returns:
        Masked string like ``"XXXX-XXXX-1234"``.
    """
    return f"XXXX-XXXX-{aadhaar_number[-4:]}"


def _transaction_signature(provider_transaction_id: str, aadhaar_number: str) -> str:
    message = f"aadhaar-transaction:{provider_transaction_id}:{hash_aadhar(aadhaar_number)}"
    return hmac.new(settings.SECRET_KEY.encode(), message.encode(), hashlib.sha256).hexdigest()


def _sign_transaction(provider_transaction_id: str, aadhaar_number: str) -> str:
    """Tie a provider transaction to the Aadhaar number it was issued for.

    Surepass verifies a code by its transaction alone, so without this a caller
    could request a code for their own Aadhaar, then submit it with someone
    else's number and sign in to that person's account.
    """
    signature = _transaction_signature(provider_transaction_id, aadhaar_number)
    return f"{provider_transaction_id}{_TRANSACTION_SEPARATOR}{signature}"


def _read_signed_transaction(signed_transaction: str, aadhaar_number: str) -> Optional[str]:
    """Return the provider transaction id, or None if it was not issued for this number."""
    provider_transaction_id, separator, signature = signed_transaction.rpartition(
        _TRANSACTION_SEPARATOR
    )
    if not separator or not provider_transaction_id:
        return None
    expected = _transaction_signature(provider_transaction_id, aadhaar_number)
    if not hmac.compare_digest(signature, expected):
        return None
    return provider_transaction_id


def _json_body(response: httpx.Response, provider_name: str) -> dict[str, Any]:
    """Parse a provider's JSON answer; anything else is a provider fault."""
    try:
        body = response.json()
    except ValueError:
        logger.error(
            "%s answered %s with a body that is not JSON", provider_name, response.status_code
        )
        raise RuntimeError("KYC provider sent an unreadable response")
    if not isinstance(body, dict):
        logger.error("%s answered %s with unexpected JSON", provider_name, response.status_code)
        raise RuntimeError("KYC provider sent an unreadable response")
    return body


def _raise_for_provider_fault(response: httpx.Response, provider_name: str) -> None:
    """Raise RuntimeError when the status means the provider, not the user, failed."""
    if response.status_code in _PROVIDER_FAULT_STATUSES or response.status_code >= 500:
        logger.error("%s request failed with status %s", provider_name, response.status_code)
        raise RuntimeError(f"KYC provider error: {response.status_code}")


async def _post_to_provider(
    url: str, payload: dict[str, Any], headers: dict[str, str], provider_name: str
) -> httpx.Response:
    async with httpx.AsyncClient(timeout=_PROVIDER_TIMEOUT_SECONDS) as client:
        try:
            return await client.post(url, json=payload, headers=headers)
        except httpx.TimeoutException:
            logger.error("%s timed out", provider_name)
            raise RuntimeError("Aadhaar KYC provider timed out. Please try again.")
        # HTTPError is the base class: it also covers UnsupportedProtocol and
        # InvalidURL, which a malformed AADHAR_KYC_URL raises.
        except httpx.HTTPError as error:
            logger.error("Cannot reach %s: %s", provider_name, type(error).__name__)
            raise RuntimeError("Cannot reach Aadhaar KYC provider. Check network.")


# ── DEV MODE mock ─────────────────────────────────────────────────────────────


async def _dev_send_otp(aadhaar_number: str, db) -> dict:
    """Mock Aadhaar OTP send for the console backend — stores OTP in DB, logs to console.

    Args:
        aadhaar_number: Aadhaar number to mock-send OTP for.
        db:             AsyncSession.

    Returns:
        Dict with ``client_id``, ``txn_id``, ``message``, and ``dev_otp``.
    """
    from app.services.otp_service import OtpPurpose, issue_otp

    # Key on the hash, never the raw number: this value is written to
    # otps.phone, and the module contract is that plaintext Aadhaar is never
    # persisted. Verification derives the same key the same way.
    key = f"{_AADHAR_PREFIX}{hash_aadhar(aadhaar_number)}"
    client_id = str(_uuid.uuid4())

    code = await issue_otp(db, key, OtpPurpose.AADHAAR, enforce_cooldown=False)

    # The console backend exists to show the code locally; it never runs in production.
    logger.info("[console] Aadhaar OTP for %s: %s", _masked(aadhaar_number), code)
    return {
        "client_id": client_id,
        "message": "OTP sent to Aadhaar-linked mobile (console mock)",
        "dev_otp": code,
        "txn_id": client_id,
    }


async def _dev_verify_otp(aadhaar_number: str, otp: str, db) -> Optional[dict]:
    """Mock Aadhaar OTP verification for the console backend — checks OTP from DB.

    Args:
        aadhaar_number: Aadhaar number being verified.
        otp:            OTP code to verify.
        db:             AsyncSession.

    Returns:
        Mock demographic dict on success, None if OTP is invalid/expired.
    """
    from app.services.otp_service import OtpPurpose, consume_otp

    key = f"{_AADHAR_PREFIX}{hash_aadhar(aadhaar_number)}"
    if not await consume_otp(db, key, OtpPurpose.AADHAAR, otp):
        logger.warning("[console] Invalid or expired Aadhaar OTP for %s", _masked(aadhaar_number))
        return None

    logger.info("[console] Aadhaar OTP verified for %s", _masked(aadhaar_number))
    return {
        "verified": True,
        "name": "Aadhaar Test User",
        "gender": "M",
        "dob": "01-01-1990",
        "state": "Gujarat",
        "zip": "380001",
    }


# ── Surepass provider ─────────────────────────────────────────────────────────
# Base URL: https://kyc-api.surepass.io/api/v1 (live), https://sandbox.surepass.io/api/v1 (sandbox)


def _surepass_headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {settings.AADHAR_KYC_API_KEY}",
        "Content-Type": "application/json",
    }


async def _surepass_send_otp(aadhaar_number: str) -> dict:
    """Request Aadhaar OTP via Surepass: ``POST /aadhaar-v2/generate-otp``.

    Returns:
        Dict with ``client_id``, ``txn_id``, and ``message``.

    Raises:
        RuntimeError:               Provider timeout, outage, bad key or unexpected answer.
        AadhaarNumberRejectedError: Surepass says the number cannot receive a code.
    """
    url = f"{settings.AADHAR_KYC_URL.rstrip('/')}/aadhaar-v2/generate-otp"
    response = await _post_to_provider(
        url, {"id_number": aadhaar_number}, _surepass_headers(), "Surepass"
    )
    _raise_for_provider_fault(response, "Surepass")
    if response.status_code == 422 or response.status_code == 400:
        logger.warning(
            "Surepass rejected %s (status %s)", _masked(aadhaar_number), response.status_code
        )
        raise AadhaarNumberRejectedError("Aadhaar number rejected by the KYC provider")
    if not response.is_success:
        logger.error("Surepass OTP send failed with status %s", response.status_code)
        raise RuntimeError(f"KYC provider error: {response.status_code}")

    body = _json_body(response, "Surepass")
    if not body.get("success"):
        logger.warning("Surepass declined to send a code for %s", _masked(aadhaar_number))
        raise AadhaarNumberRejectedError("Aadhaar number rejected by the KYC provider")

    client_id = (body.get("data") or {}).get("client_id")
    if not client_id:
        logger.error("Surepass response missing client_id")
        raise RuntimeError("KYC provider did not return a client_id")

    logger.info("Surepass OTP sent for %s, client_id=%s", _masked(aadhaar_number), client_id)
    return {
        "client_id": client_id,
        "txn_id": client_id,
        "message": "OTP sent to Aadhaar-linked mobile",
    }


async def _surepass_verify_otp(client_id: str, otp: str) -> Optional[dict]:
    """Verify Aadhaar OTP via Surepass: ``POST /aadhaar-v2/submit-otp``.

    Returns:
        Demographic dict, or None if the code is wrong or expired.

    Raises:
        RuntimeError: Provider timeout, outage, bad key or unreadable answer.
    """
    url = f"{settings.AADHAR_KYC_URL.rstrip('/')}/aadhaar-v2/submit-otp"
    response = await _post_to_provider(
        url, {"client_id": client_id, "otp": otp}, _surepass_headers(), "Surepass"
    )
    _raise_for_provider_fault(response, "Surepass")
    if not response.is_success:
        logger.warning("Surepass OTP verify refused with status %s", response.status_code)
        return None

    body = _json_body(response, "Surepass")
    if not body.get("success"):
        logger.warning("Surepass OTP verify: success=false")
        return None

    kyc = body.get("data") or {}
    logger.info("Surepass OTP verified for client_id=%s", client_id)
    return {
        "verified": True,
        "name": kyc.get("full_name"),
        "gender": kyc.get("gender"),
        "dob": kyc.get("dob"),
        "state": (kyc.get("address") or {}).get("state"),
        "zip": kyc.get("zip"),
    }


# ── IDfy provider ─────────────────────────────────────────────────────────────
# The paths below have not been checked against IDfy's EVE documentation
# (https://eve-api-docs.idfy.com); confirm them with IDfy before using this backend.


def _idfy_headers() -> dict[str, str]:
    return {
        "api-key": settings.AADHAR_KYC_API_KEY,
        "account-id": settings.AADHAR_KYC_ACCOUNT_ID,
        "Content-Type": "application/json",
    }


async def _idfy_send_otp(aadhaar_number: str) -> dict:
    """Request Aadhaar OTP via IDfy: ``POST /generate_aadhaar_otp``.

    Returns:
        Dict with ``client_id``, ``txn_id``, and ``message``.

    Raises:
        RuntimeError: Provider timeout, error response, or no code sent.
    """
    url = f"{settings.AADHAR_KYC_URL.rstrip('/')}/generate_aadhaar_otp"
    task_id = str(_uuid.uuid4())
    payload = {
        "task_id": task_id,
        "group_id": str(_uuid.uuid4()),
        "data": {"aadhaar_number": aadhaar_number},
    }
    response = await _post_to_provider(url, payload, _idfy_headers(), "IDfy")
    if not response.is_success:
        logger.error("IDfy OTP send failed with status %s", response.status_code)
        raise RuntimeError(f"KYC provider error: {response.status_code}")

    body = _json_body(response, "IDfy")
    if not (body.get("result") or {}).get("is_otp_sent"):
        raise RuntimeError("IDfy could not send OTP. Check Aadhaar number.")

    request_id = body.get("request_id", task_id)
    logger.info("IDfy OTP sent for %s, request_id=%s", _masked(aadhaar_number), request_id)
    return {
        "client_id": request_id,
        "txn_id": request_id,
        "message": "OTP sent to Aadhaar-linked mobile",
    }


async def _idfy_verify_otp(aadhaar_number: str, otp: str, request_id: str) -> Optional[dict]:
    """Verify Aadhaar OTP via IDfy: ``POST /submit_aadhaar_otp``.

    Returns:
        Demographic dict, or None if the code is wrong.

    Raises:
        RuntimeError: Provider timeout, outage, bad key or unreadable answer.
    """
    url = f"{settings.AADHAR_KYC_URL.rstrip('/')}/submit_aadhaar_otp"
    payload = {
        "task_id": str(_uuid.uuid4()),
        "group_id": str(_uuid.uuid4()),
        "data": {
            "aadhaar_number": aadhaar_number,
            "otp": otp,
            "request_id": request_id,
        },
    }
    response = await _post_to_provider(url, payload, _idfy_headers(), "IDfy")
    _raise_for_provider_fault(response, "IDfy")
    if not response.is_success:
        logger.warning("IDfy OTP verify refused with status %s", response.status_code)
        return None

    body = _json_body(response, "IDfy")
    aadhaar_data = ((body.get("result") or {}).get("entity") or {}).get("aadhaar_data") or {}
    if not aadhaar_data:
        logger.warning("IDfy OTP verify: aadhaar_data missing in response")
        return None

    logger.info("IDfy OTP verified for %s", _masked(aadhaar_number))
    return {
        "verified": True,
        "name": aadhaar_data.get("name"),
        "gender": aadhaar_data.get("gender"),
        "dob": aadhaar_data.get("dob"),
        "state": (aadhaar_data.get("address") or {}).get("state"),
        "zip": aadhaar_data.get("zip"),
    }


# ── Public API ────────────────────────────────────────────────────────────────


def _require_kyc_config() -> None:
    """Raise unless the KYC provider is fully configured.

    Both the send and verify paths need this, so a missing URL is a 503 and
    never a 500.

    Raises:
        RuntimeError: If the API key or base URL is missing.
    """
    if not settings.AADHAR_KYC_API_KEY:
        logger.error("AADHAR_KYC_API_KEY is not configured")
        raise RuntimeError("Aadhaar KYC is not configured")
    if not settings.AADHAR_KYC_URL:
        logger.error("AADHAR_KYC_URL is not configured")
        raise RuntimeError("Aadhaar KYC is not configured")


async def _send_with_backend(aadhaar_number: str, db) -> dict:
    if settings.AADHAAR_BACKEND == "console":
        return await _dev_send_otp(aadhaar_number, db)

    _require_kyc_config()
    provider = settings.AADHAAR_BACKEND
    logger.info("Sending Aadhaar OTP via provider '%s' for %s", provider, _masked(aadhaar_number))
    if provider == "surepass":
        return await _surepass_send_otp(aadhaar_number)
    if provider == "idfy":
        return await _idfy_send_otp(aadhaar_number)
    raise RuntimeError(f"Unknown AADHAAR_BACKEND: '{provider}'. Use 'surepass' or 'idfy'.")


async def send_aadhar_otp(aadhaar_number: str, db) -> dict:
    """Request an OTP for the given Aadhaar number (provider-agnostic).

    Routes to the configured KYC provider based on ``AADHAAR_BACKEND``.
    With ``AADHAAR_BACKEND="console"``, uses a fully mocked implementation.

    Args:
        aadhaar_number: 12-digit Aadhaar number (pre-validated by caller).
        db:             AsyncSession (used by the console backend only).

    Returns:
        Dict with ``client_id``, ``txn_id``, ``message`` (and ``dev_otp`` with
        the console backend). ``client_id`` and ``txn_id`` are the same signed
        transaction, valid only with this Aadhaar number.

    Raises:
        RuntimeError:               Provider configuration error or API failure.
        AadhaarNumberRejectedError: The provider says the number cannot receive a code.
    """
    provider_result = await _send_with_backend(aadhaar_number, db)
    signed_transaction = _sign_transaction(provider_result["client_id"], aadhaar_number)
    return {**provider_result, "client_id": signed_transaction, "txn_id": signed_transaction}


async def verify_aadhar_otp(
    aadhaar_number: str, otp: str, signed_transaction: str, db
) -> Optional[dict]:
    """Verify an Aadhaar OTP (provider-agnostic).

    Routes to the configured KYC provider. With ``AADHAAR_BACKEND="console"``,
    checks against the OTP stored in the database by ``send_aadhar_otp``.

    Args:
        aadhaar_number:     12-digit Aadhaar number.
        otp:                6-digit OTP from the Aadhaar-linked mobile.
        signed_transaction: The ``client_id`` returned by ``send_aadhar_otp``.
        db:                 AsyncSession (used by the console backend only).

    Returns:
        Demographic dict (verified, name, gender, dob, state, zip) on success,
        None if the OTP is invalid or expired, or the transaction was issued
        for a different Aadhaar number.

    Raises:
        RuntimeError: On provider configuration error or API failure.
    """
    provider_transaction_id = _read_signed_transaction(signed_transaction, aadhaar_number)
    if provider_transaction_id is None:
        logger.warning("Aadhaar transaction does not match %s", _masked(aadhaar_number))
        return None

    if settings.AADHAAR_BACKEND == "console":
        return await _dev_verify_otp(aadhaar_number, otp, db)

    _require_kyc_config()
    provider = settings.AADHAAR_BACKEND
    logger.info("Verifying Aadhaar OTP via provider '%s'", provider)
    if provider == "surepass":
        # Surepass checks the code by its transaction alone; the signature above
        # is what ties that transaction to this Aadhaar number.
        return await _surepass_verify_otp(provider_transaction_id, otp)
    if provider == "idfy":
        return await _idfy_verify_otp(aadhaar_number, otp, provider_transaction_id)
    raise RuntimeError(f"Unknown AADHAAR_BACKEND: '{provider}'. Use 'surepass' or 'idfy'.")

"""One-time codes: stored hashed, bound to a purpose, limited, and used once.

Before `app/services/otp_service.py` the codes sat in plain text, a sign-in code
also reset the account's password, wrong guesses were unlimited, and two
concurrent requests could consume one code. Changing the phone number also left
every access token working until it expired.
"""

import pytest
from sqlalchemy import select

from app.models.otp_model import OTP
from app.services.otp_service import MAX_ATTEMPTS, OtpPurpose, consume_otp, issue_otp
from tests.conftest import auth_header
from tests.support.async_db import make_async_user

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio

PHONE = "+919812345678"
NEW_PASSWORD = "N3w-Passw0rd!"  # pragma: allowlist secret


def _wrong(code: str) -> str:
    return "000000" if code != "000000" else "111111"


async def test_otp_is_stored_without_the_code(async_session):
    code = await issue_otp(async_session, PHONE, OtpPurpose.LOGIN)

    row = (await async_session.scalars(select(OTP).where(OTP.phone == PHONE))).one()

    assert code not in row.code_hash
    assert not hasattr(row, "code")


async def test_otp_works_only_for_the_purpose_it_was_sent_for(async_session):
    code = await issue_otp(async_session, PHONE, OtpPurpose.LOGIN)

    assert await consume_otp(async_session, PHONE, OtpPurpose.PASSWORD_RESET, code) is False
    assert await consume_otp(async_session, PHONE, OtpPurpose.LOGIN, code) is True


async def test_otp_is_consumed_only_once(async_session):
    code = await issue_otp(async_session, PHONE, OtpPurpose.LOGIN)

    assert await consume_otp(async_session, PHONE, OtpPurpose.LOGIN, code) is True
    assert await consume_otp(async_session, PHONE, OtpPurpose.LOGIN, code) is False


async def test_otp_is_burned_after_too_many_wrong_attempts(async_session):
    code = await issue_otp(async_session, PHONE, OtpPurpose.LOGIN)
    for _ in range(MAX_ATTEMPTS):
        assert await consume_otp(async_session, PHONE, OtpPurpose.LOGIN, _wrong(code)) is False

    assert await consume_otp(async_session, PHONE, OtpPurpose.LOGIN, code) is False


async def test_newer_otp_supersedes_the_previous_one(async_session):
    first = await issue_otp(async_session, PHONE, OtpPurpose.LOGIN)
    second = await issue_otp(async_session, PHONE, OtpPurpose.LOGIN, enforce_cooldown=False)

    if first != second:
        assert await consume_otp(async_session, PHONE, OtpPurpose.LOGIN, first) is False
    assert await consume_otp(async_session, PHONE, OtpPurpose.LOGIN, second) is True


async def test_reset_password_returns_400_for_a_sign_in_code(async_client, async_session):
    user = await make_async_user(async_session, phone=PHONE)
    sign_in_code = await issue_otp(async_session, PHONE, OtpPurpose.LOGIN)

    response = await async_client.post(
        "/auth/reset-password",
        json={
            "phone": user.phone,
            "code": sign_in_code,
            "new_password": NEW_PASSWORD,
            "confirm_password": NEW_PASSWORD,
        },
    )

    assert response.status_code == 400


async def test_verify_otp_signs_in_with_a_sign_in_code(async_client, async_session):
    code = await issue_otp(async_session, PHONE, OtpPurpose.LOGIN)

    response = await async_client.post("/auth/verify-otp", json={"phone": PHONE, "code": code})

    assert response.status_code == 200
    assert response.json()["access_token"]


async def test_phone_change_ends_existing_access_tokens(async_client, async_session):
    user = await make_async_user(async_session)
    old_headers = auth_header(user)
    new_phone = "+919898989898"
    code = await issue_otp(async_session, new_phone, OtpPurpose.PHONE_CHANGE)

    changed = await async_client.post(
        "/auth/phone/change/verify",
        json={"new_phone": new_phone, "code": code},
        headers=old_headers,
    )
    after = await async_client.get("/auth/me", headers=old_headers)

    assert changed.status_code == 200
    assert after.status_code == 401

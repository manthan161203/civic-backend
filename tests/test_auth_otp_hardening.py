"""One-time codes: stored hashed, bound to a purpose, limited, and used once.

Before `app/services/otp_service.py` the codes sat in plain text, a sign-in code
also reset the account's password, wrong guesses were unlimited, and two
concurrent requests could consume one code. Changing the phone number also left
every access token working until it expired.
"""

import asyncio
import contextlib
import uuid

import pytest
from sqlalchemy import delete, select, update

from app.models.otp_model import OTP
from app.repositories.auth_repository import OtpRepository
from app.services.otp_service import (
    MAX_ATTEMPTS,
    OtpCooldownError,
    OtpPurpose,
    consume_otp,
    issue_otp,
)
from tests.conftest import auth_header
from tests.support.async_db import make_async_user

pytest_plugins = ["tests.support.async_db", "tests.support.concurrency"]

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
        "/api/v1/auth/reset-password",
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

    response = await async_client.post(
        "/api/v1/auth/verify-otp", json={"phone": PHONE, "code": code}
    )

    assert response.status_code == 200
    assert response.json()["data"]["access_token"]


async def test_phone_change_ends_existing_access_tokens(async_client, async_session):
    user = await make_async_user(async_session)
    old_headers = auth_header(user)
    new_phone = "+919898989898"
    code = await issue_otp(async_session, new_phone, OtpPurpose.PHONE_CHANGE)

    changed = await async_client.post(
        "/api/v1/me/phone/verify",
        json={"new_phone": new_phone, "code": code},
        headers=old_headers,
    )
    after = await async_client.get("/api/v1/me", headers=old_headers)

    assert changed.status_code == 200
    assert after.status_code == 401


async def test_otp_used_code_stays_used_when_a_stale_wrong_guess_lands_after_it(
    async_session, monkeypatch
):
    """A wrong guess that read the code before a correct guess used it must not revive it."""
    code = await issue_otp(async_session, PHONE, OtpPurpose.LOGIN)
    find_active = OtpRepository.find_active

    async def find_then_used_by_another_request(self, *args, **kwargs):
        otp = await find_active(self, *args, **kwargs)
        # The correct guess commits between this request's read and its write.
        await self.session.execute(update(OTP).where(OTP.id == otp.id).values(is_used=True))
        return otp

    monkeypatch.setattr(OtpRepository, "find_active", find_then_used_by_another_request)
    assert await consume_otp(async_session, PHONE, OtpPurpose.LOGIN, _wrong(code)) is False
    monkeypatch.undo()

    assert await async_session.scalar(select(OTP.is_used).where(OTP.phone == PHONE)) is True
    assert await consume_otp(async_session, PHONE, OtpPurpose.LOGIN, code) is False


async def test_otp_correct_code_is_refused_once_wrong_guesses_reach_the_limit(async_session):
    """Parallel wrong guesses each read a low count and none burns the code; the count must."""
    code = await issue_otp(async_session, PHONE, OtpPurpose.LOGIN)
    await async_session.execute(
        update(OTP).where(OTP.phone == PHONE).values(attempt_count=MAX_ATTEMPTS)
    )

    assert await consume_otp(async_session, PHONE, OtpPurpose.LOGIN, code) is False


async def test_otp_two_parallel_sends_issue_one_code(committing_session_factory, monkeypatch):
    phone = f"+9197{uuid.uuid4().int % 10**8:08d}"
    requests_that_read = 0
    both_have_read = asyncio.Event()
    find_latest = OtpRepository.find_latest_issued_at

    async def find_latest_then_wait_for_the_other_request(self, *args, **kwargs):
        nonlocal requests_that_read
        latest = await find_latest(self, *args, **kwargs)
        requests_that_read += 1
        if requests_that_read == 2:
            both_have_read.set()
        # Without a lock both requests see "no recent code" before either inserts one.
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(both_have_read.wait(), timeout=0.5)
        return latest

    monkeypatch.setattr(
        OtpRepository, "find_latest_issued_at", find_latest_then_wait_for_the_other_request
    )

    async def send_code() -> str:
        async with committing_session_factory() as session:
            try:
                await issue_otp(session, phone, OtpPurpose.LOGIN)
            except OtpCooldownError:
                return "cooldown"
            return "sent"

    try:
        outcomes = await asyncio.gather(send_code(), send_code())
    finally:
        async with committing_session_factory() as session:
            await session.execute(delete(OTP).where(OTP.phone == phone))
            await session.commit()

    assert sorted(outcomes) == ["cooldown", "sent"]

"""Where a one-time code goes under OTP_DELIVERY: SMS, the account's email, or both."""

from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select

from app.core.config import settings
from app.models.otp_model import OTP
from app.services import otp_delivery_service
from app.services.otp_service import OtpPurpose
from tests.conftest import auth_header
from tests.support.async_db import make_async_user

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio

EMAIL = "ravi.kumar@example.com"


@pytest.fixture(autouse=True)
def echo_codes(monkeypatch):
    """Codes come back in the response, as in development, so tests can use them."""
    monkeypatch.setattr(settings, "OTP_ECHO_IN_RESPONSE", True)


@pytest.fixture
def channels(monkeypatch):
    """Both senders replaced; each records (address, code[, purpose]) and reports success."""
    sms = AsyncMock(return_value=True)
    email = AsyncMock(return_value=True)
    monkeypatch.setattr(otp_delivery_service, "send_otp", sms)
    monkeypatch.setattr(otp_delivery_service.email_service, "send_one_time_code", email)
    return {"sms": sms, "email": email}


async def _codes_stored_for(async_session, phone: str) -> int:
    return await async_session.scalar(
        select(func.count()).select_from(OTP).where(OTP.phone == phone)
    )


async def test_otp_delivery_email_sends_the_sign_in_code_to_the_account_email(
    async_client, async_session, channels, monkeypatch
):
    monkeypatch.setattr(settings, "OTP_DELIVERY", "email")
    user = await make_async_user(async_session, email=EMAIL)

    response = await async_client.post("/api/v1/auth/send-otp", json={"phone": user.phone})

    assert response.status_code == 200, response.text
    body = response.json()["data"]
    assert body["message"] == "OTP sent to your email r•••@example.com"
    channels["email"].assert_awaited_once_with(EMAIL, body["dev_otp"], OtpPurpose.LOGIN)
    channels["sms"].assert_not_awaited()


async def test_otp_delivery_email_code_signs_the_user_in(
    async_client, async_session, channels, monkeypatch
):
    monkeypatch.setattr(settings, "OTP_DELIVERY", "email")
    user = await make_async_user(async_session, email=EMAIL)
    sent = await async_client.post("/api/v1/auth/send-otp", json={"phone": user.phone})

    verified = await async_client.post(
        "/api/v1/auth/verify-otp",
        json={"phone": user.phone, "code": sent.json()["data"]["dev_otp"]},
    )

    assert verified.status_code == 200, verified.text
    assert verified.json()["data"]["user"]["id"] == str(user.id)


@pytest.mark.parametrize("has_account", [False, True])
async def test_otp_delivery_email_refuses_a_number_with_no_email_and_stores_no_code(
    async_client, async_session, channels, monkeypatch, has_account
):
    monkeypatch.setattr(settings, "OTP_DELIVERY", "email")
    phone = "+919800011122"
    if has_account:
        await make_async_user(async_session, phone=phone, email=None)

    response = await async_client.post("/api/v1/auth/send-otp", json={"phone": phone})

    assert response.status_code == 400
    assert "sent by email" in response.json()["message"]
    assert await _codes_stored_for(async_session, phone) == 0
    channels["email"].assert_not_awaited()
    channels["sms"].assert_not_awaited()


async def test_otp_delivery_both_counts_the_code_as_sent_when_only_email_works(
    async_client, async_session, channels, monkeypatch
):
    monkeypatch.setattr(settings, "OTP_DELIVERY", "both")
    channels["sms"].return_value = False
    user = await make_async_user(async_session, email=EMAIL)

    response = await async_client.post("/api/v1/auth/send-otp", json={"phone": user.phone})

    assert response.status_code == 200, response.text
    assert (
        response.json()["data"]["message"] == "OTP sent by SMS and to your email r•••@example.com"
    )
    channels["sms"].assert_awaited_once()
    channels["email"].assert_awaited_once()


async def test_otp_delivery_both_texts_a_number_with_no_email(
    async_client, async_session, channels, monkeypatch
):
    monkeypatch.setattr(settings, "OTP_DELIVERY", "both")
    user = await make_async_user(async_session, email=None)

    response = await async_client.post("/api/v1/auth/send-otp", json={"phone": user.phone})

    assert response.status_code == 200, response.text
    assert response.json()["data"]["message"] == "OTP sent successfully"
    channels["sms"].assert_awaited_once()
    channels["email"].assert_not_awaited()


async def test_otp_delivery_sms_is_unchanged(async_client, async_session, channels, monkeypatch):
    monkeypatch.setattr(settings, "OTP_DELIVERY", "sms")
    user = await make_async_user(async_session, email=EMAIL)

    response = await async_client.post("/api/v1/auth/send-otp", json={"phone": user.phone})

    assert response.status_code == 200, response.text
    assert response.json()["data"]["message"] == "OTP sent successfully"
    channels["sms"].assert_awaited_once_with(user.phone, response.json()["data"]["dev_otp"])
    channels["email"].assert_not_awaited()


async def test_otp_delivery_returns_503_when_no_channel_takes_the_code(
    async_client, async_session, channels, monkeypatch
):
    monkeypatch.setattr(settings, "OTP_DELIVERY", "email")
    channels["email"].return_value = False
    user = await make_async_user(async_session, email=EMAIL)

    response = await async_client.post("/api/v1/auth/send-otp", json={"phone": user.phone})

    assert response.status_code == 503
    assert "email" in response.json()["message"]


async def test_otp_delivery_email_refuses_a_phone_change_and_stores_no_code(
    async_client, async_session, channels, monkeypatch
):
    monkeypatch.setattr(settings, "OTP_DELIVERY", "email")
    user = await make_async_user(async_session, email=EMAIL)
    new_phone = "+919800033344"

    response = await async_client.post(
        "/api/v1/me/phone/send-otp", headers=auth_header(user), json={"new_phone": new_phone}
    )

    assert response.status_code == 503
    assert "text message to the new number" in response.json()["message"]
    assert await _codes_stored_for(async_session, new_phone) == 0
    channels["email"].assert_not_awaited()
    channels["sms"].assert_not_awaited()


async def test_otp_delivery_both_texts_a_phone_change_and_never_emails_it(
    async_client, async_session, channels, monkeypatch
):
    monkeypatch.setattr(settings, "OTP_DELIVERY", "both")
    user = await make_async_user(async_session, email=EMAIL)

    response = await async_client.post(
        "/api/v1/me/phone/send-otp", headers=auth_header(user), json={"new_phone": "+919800055566"}
    )

    assert response.status_code == 200, response.text
    channels["sms"].assert_awaited_once()
    channels["email"].assert_not_awaited()


async def test_otp_delivery_email_sends_a_password_reset_code_to_the_account_email(
    async_client, async_session, channels, monkeypatch
):
    monkeypatch.setattr(settings, "OTP_DELIVERY", "email")
    user = await make_async_user(async_session, email=EMAIL)

    response = await async_client.post(
        "/api/v1/auth/forgot-password", json={"identifier": user.phone}
    )

    assert response.status_code == 200, response.text
    channels["email"].assert_awaited_once()
    assert channels["email"].await_args.args[0] == EMAIL
    assert channels["email"].await_args.args[2] == OtpPurpose.PASSWORD_RESET


async def test_otp_delivery_email_password_reset_without_an_email_answers_the_same_and_sends_nothing(
    async_client, async_session, channels, monkeypatch
):
    monkeypatch.setattr(settings, "OTP_DELIVERY", "email")
    user = await make_async_user(async_session, email=None)
    unknown = await async_client.post(
        "/api/v1/auth/forgot-password", json={"identifier": "+919800077788"}
    )

    response = await async_client.post(
        "/api/v1/auth/forgot-password", json={"identifier": user.phone}
    )

    assert response.status_code == unknown.status_code == 200
    assert response.json()["message"] == unknown.json()["message"]
    assert await _codes_stored_for(async_session, user.phone) == 0
    channels["email"].assert_not_awaited()
    channels["sms"].assert_not_awaited()


async def test_phone_change_returns_phone_change_unavailable_code_when_codes_go_by_email(
    async_client, async_session, channels, monkeypatch
):
    monkeypatch.setattr(settings, "OTP_DELIVERY", "email")
    user = await make_async_user(async_session, email=EMAIL)

    response = await async_client.post(
        "/api/v1/me/phone/send-otp", headers=auth_header(user), json={"new_phone": "+919800077788"}
    )

    assert response.status_code == 503
    assert response.json()["errors"][0]["code"] == "phone_change_unavailable"


@pytest.mark.parametrize(
    ("channel", "is_enabled"), [("email", False), ("sms", True), ("both", True)]
)
async def test_meta_phone_change_enabled_follows_otp_delivery_when_read(
    async_client, monkeypatch, channel, is_enabled
):
    monkeypatch.setattr(settings, "OTP_DELIVERY", channel)

    response = await async_client.get("/api/v1/meta")

    assert response.status_code == 200
    assert response.json()["data"]["phone_change_enabled"] is is_enabled

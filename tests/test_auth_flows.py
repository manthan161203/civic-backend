"""/api/v1/auth: the sign-in flows, token rotation, and the Google and password-reset fixes."""

from unittest.mock import AsyncMock

import pytest

from app.constants.enums import UserRole
from app.core.config import settings
from app.core.security import hash_password
from app.core.time import now_utc
from app.repositories.user_repository import UserRepository
from app.services import auth_service
from tests.support.async_db import make_async_user

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio

PHONE = "+919811122233"
PASSWORD = "Str0ng-Passw0rd!"  # pragma: allowlist secret
NEW_PASSWORD = "N3w-Passw0rd!"  # pragma: allowlist secret


@pytest.fixture(autouse=True)
def echo_codes(monkeypatch):
    """Codes come back in the response, as in development, so tests can use them."""
    monkeypatch.setattr(settings, "OTP_ECHO_IN_RESPONSE", True)


async def sign_in_with_new_code(async_client, phone: str = PHONE) -> dict:
    sent = await async_client.post("/api/v1/auth/send-otp", json={"phone": phone})
    assert sent.status_code == 200, sent.text
    code = sent.json()["data"]["dev_otp"]
    verified = await async_client.post(
        "/api/v1/auth/verify-otp", json={"phone": phone, "code": code}
    )
    assert verified.status_code == 200, verified.text
    return verified.json()["data"]


async def test_phone_code_sign_in_creates_a_citizen_and_returns_tokens_in_envelope(async_client):
    tokens = await sign_in_with_new_code(async_client)

    assert tokens["user"]["role"] == UserRole.CITIZEN
    assert tokens["user"]["phone"] == PHONE
    me = await async_client.get(
        "/api/v1/me", headers={"Authorization": f"Bearer {tokens['access_token']}"}
    )
    assert me.json()["data"]["phone"] == PHONE


async def test_second_code_within_a_minute_returns_429_envelope(async_client):
    await async_client.post("/api/v1/auth/send-otp", json={"phone": PHONE})

    response = await async_client.post("/api/v1/auth/send-otp", json={"phone": PHONE})

    assert response.status_code == 429
    assert response.json()["success"] is False
    assert "Please wait" in response.json()["message"]


async def test_wrong_code_returns_400(async_client):
    sent = await async_client.post("/api/v1/auth/send-otp", json={"phone": PHONE})
    wrong_code = "000000" if sent.json()["data"]["dev_otp"] != "000000" else "111111"

    response = await async_client.post(
        "/api/v1/auth/verify-otp", json={"phone": PHONE, "code": wrong_code}
    )

    assert response.status_code == 400
    assert response.json()["message"] == "Invalid or expired OTP"


async def test_refresh_rotates_and_the_old_refresh_token_stops_working(async_client):
    tokens = await sign_in_with_new_code(async_client)

    rotated = await async_client.post(
        "/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
    )
    replayed = await async_client.post(
        "/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
    )

    assert rotated.status_code == 200
    assert rotated.json()["data"]["refresh_token"] != tokens["refresh_token"]
    assert replayed.status_code == 401


async def test_logout_revokes_the_refresh_token(async_client):
    tokens = await sign_in_with_new_code(async_client)

    await async_client.post("/api/v1/auth/logout", json={"refresh_token": tokens["refresh_token"]})
    response = await async_client.post(
        "/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
    )

    assert response.status_code == 401


async def test_password_login_distinguishes_wrong_password_and_code_only_account(
    async_client, async_session
):
    with_password = await make_async_user(async_session, password_hash=hash_password(PASSWORD))
    code_only = await make_async_user(async_session)

    wrong = await async_client.post(
        "/api/v1/auth/login",
        json={"identifier": with_password.phone, "password": "nope"},  # pragma: allowlist secret
    )
    no_password = await async_client.post(
        "/api/v1/auth/login", json={"identifier": code_only.phone, "password": PASSWORD}
    )
    right = await async_client.post(
        "/api/v1/auth/login", json={"identifier": with_password.phone, "password": PASSWORD}
    )

    assert wrong.status_code == 401
    assert no_password.status_code == 400
    assert right.status_code == 200


async def test_register_then_check_phone_and_duplicate_returns_409(async_client):
    body = {
        "phone": "9811100000",
        "name": "New Citizen",
        "email": "new.citizen@example.com",
        "password": PASSWORD,
        "confirm_password": PASSWORD,
    }

    created = await async_client.post("/api/v1/auth/register", json=body)
    duplicate = await async_client.post("/api/v1/auth/register", json=body)
    status = await async_client.get("/api/v1/auth/check-phone", params={"phone": "9811100000"})

    assert created.status_code == 201, created.text
    assert duplicate.status_code == 409
    assert status.json()["data"] == {"is_registered": True}


async def test_tokens_from_password_reset_work_immediately(async_client, async_session):
    """The new session is issued in the same second as the cutoff that ends the old ones.

    With a whole-second `iat` the new access token looked older than the cutoff
    and was rejected on its first use.
    """
    user = await make_async_user(async_session, phone=PHONE, password_hash=hash_password(PASSWORD))
    await async_client.post("/api/v1/auth/forgot-password", json={"identifier": PHONE})
    from app.services.otp_service import OtpPurpose, issue_otp

    code = await issue_otp(async_session, PHONE, OtpPurpose.PASSWORD_RESET, enforce_cooldown=False)

    reset = await async_client.post(
        "/api/v1/auth/reset-password",
        json={
            "phone": PHONE,
            "code": code,
            "new_password": NEW_PASSWORD,
            "confirm_password": NEW_PASSWORD,
        },
    )
    me = await async_client.get(
        "/api/v1/me", headers={"Authorization": f"Bearer {reset.json()['data']['access_token']}"}
    )

    assert reset.status_code == 200, reset.text
    assert me.status_code == 200
    assert me.json()["data"]["id"] == str(user.id)


async def _reset_code_for(async_session, phone: str = PHONE) -> str:
    from app.services.otp_service import OtpPurpose, issue_otp

    return await issue_otp(async_session, phone, OtpPurpose.PASSWORD_RESET, enforce_cooldown=False)


async def test_verify_reset_code_accepts_the_right_code_without_using_it(
    async_client, async_session
):
    """B83: the app's Verify step said "verified" for any six digits; nothing was checked."""
    await make_async_user(async_session, phone=PHONE, password_hash=hash_password(PASSWORD))
    code = await _reset_code_for(async_session)

    verified = await async_client.post(
        "/api/v1/auth/verify-reset-code", json={"phone": PHONE, "code": code}
    )
    reset = await async_client.post(
        "/api/v1/auth/reset-password",
        json={
            "phone": PHONE,
            "code": code,
            "new_password": NEW_PASSWORD,
            "confirm_password": NEW_PASSWORD,
        },
    )

    assert verified.status_code == 200, verified.text
    assert reset.status_code == 200, reset.text


async def test_verify_reset_code_returns_400_for_a_wrong_code_and_counts_the_guess(
    async_client, async_session
):
    from app.services.otp_service import MAX_ATTEMPTS

    await make_async_user(async_session, phone=PHONE, password_hash=hash_password(PASSWORD))
    code = await _reset_code_for(async_session)
    wrong_code = "000000" if code != "000000" else "111111"

    answers = [
        await async_client.post(
            "/api/v1/auth/verify-reset-code", json={"phone": PHONE, "code": wrong_code}
        )
        for _ in range(MAX_ATTEMPTS)
    ]
    # Five wrong guesses burn the code: the right one no longer works anywhere.
    right_after = await async_client.post(
        "/api/v1/auth/verify-reset-code", json={"phone": PHONE, "code": code}
    )

    assert {answer.status_code for answer in answers} == {400}
    assert answers[0].json()["message"] == "Invalid or expired OTP"
    assert right_after.status_code == 400


async def test_verify_reset_code_returns_400_for_a_sign_in_code(async_client, async_session):
    await make_async_user(async_session, phone=PHONE)
    sent = await async_client.post("/api/v1/auth/send-otp", json={"phone": PHONE})

    response = await async_client.post(
        "/api/v1/auth/verify-reset-code",
        json={"phone": PHONE, "code": sent.json()["data"]["dev_otp"]},
    )

    assert response.status_code == 400


async def test_forgot_password_answers_the_same_for_unknown_accounts(async_client):
    response = await async_client.post(
        "/api/v1/auth/forgot-password", json={"identifier": "nobody@example.com"}
    )

    assert response.status_code == 200
    assert response.json()["message"] == "If an account exists, a reset OTP has been sent."


async def test_google_sign_in_does_not_link_an_unverified_email(
    async_client, async_session, monkeypatch
):
    """An unverified Google email proves nothing; linking on it handed over someone else's account."""
    victim = await make_async_user(async_session, email="victim@example.com")
    monkeypatch.setattr(
        "app.integrations.google_auth.google_auth_client.verify_google_id_token",
        lambda id_token: {
            "google_id": "attacker-google-id",
            "email": "victim@example.com",
            "name": "Attacker",
            "email_verified": False,
        },
    )

    response = await async_client.post("/api/v1/auth/google", json={"id_token": "token"})

    assert response.status_code == 200, response.text
    signed_in = response.json()["data"]["user"]
    assert signed_in["id"] != str(victim.id)
    assert signed_in["email"] is None
    assert victim.google_id is None


async def test_google_sign_in_links_a_verified_email(async_client, async_session, monkeypatch):
    owner = await make_async_user(
        async_session, email="owner@example.com", email_verified_at=now_utc()
    )
    monkeypatch.setattr(
        "app.integrations.google_auth.google_auth_client.verify_google_id_token",
        lambda id_token: {
            "google_id": "owner-google-id",
            "email": "owner@example.com",
            "name": "Owner",
            "email_verified": True,
        },
    )

    response = await async_client.post("/api/v1/auth/google", json={"id_token": "token"})

    assert response.json()["data"]["user"]["id"] == str(owner.id)
    assert owner.google_id == "owner-google-id"


async def test_aadhaar_sign_in_with_console_backend(async_client, monkeypatch):
    monkeypatch.setattr(settings, "AADHAAR_BACKEND", "console")
    sent = await async_client.post(
        "/api/v1/auth/aadhaar/send-otp", json={"aadhaar_number": "234567890123"}
    )
    assert sent.status_code == 200, sent.text
    sent_data = sent.json()["data"]

    verified = await async_client.post(
        "/api/v1/auth/aadhaar/verify",
        json={
            "aadhaar_number": "234567890123",
            "otp": sent_data["dev_otp"],
            "txn_id": sent_data["client_id"],
        },
    )

    assert verified.status_code == 200, verified.text
    assert verified.json()["data"]["user"]["aadhar_verified"] is True


async def test_is_phone_identifier_accepts_both_spellings():
    assert auth_service.normalize_phone("9876543210") == "+919876543210"
    assert auth_service.normalize_phone(" +919876543210 ") == "+919876543210"
    assert auth_service.is_phone_identifier("9876543210")
    assert not auth_service.is_phone_identifier("someone@example.com")


async def test_register_returns_409_when_a_parallel_request_took_the_phone(
    async_client, async_session, monkeypatch
):
    """Both requests pass the "is it taken?" check; the database's unique index stops the
    second, and that must read as a conflict, not a server error."""
    await make_async_user(async_session, phone="+919811100001")
    monkeypatch.setattr(UserRepository, "is_phone_taken", AsyncMock(return_value=False))

    response = await async_client.post(
        "/api/v1/auth/register",
        json={
            "phone": "9811100001",
            "name": "Second Citizen",
            "email": "second.citizen@example.com",
            "password": PASSWORD,
            "confirm_password": PASSWORD,
        },
    )

    assert response.status_code == 409, response.text

"""/api/v1/auth/google: linking by email needs a confirmed address; the admin console never signs up."""

import pytest
from sqlalchemy import func, select

from app.constants.enums import UserRole
from app.core.config import settings
from app.core.time import now_utc
from app.integrations.google_auth import google_auth_client
from app.models import User
from tests.conftest import auth_header
from tests.support.async_db import make_async_user

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio

VERIFIER = "app.integrations.google_auth.google_auth_client.verify_google_id_token"


def google_account(google_id: str, email: str) -> dict:
    return {"google_id": google_id, "email": email, "name": "Google User", "email_verified": True}


def sign_in_as(monkeypatch, google_id: str, email: str) -> None:
    monkeypatch.setattr(VERIFIER, lambda id_token: google_account(google_id, email))


async def count_users(async_session) -> int:
    return (await async_session.execute(select(func.count()).select_from(User))).scalar_one()


async def test_google_sign_in_returns_409_when_the_matching_email_is_unconfirmed(
    async_client, async_session, monkeypatch
):
    # Anyone can type any address on their own profile; this account never proved it.
    squatter = await make_async_user(async_session, email="victim@example.com")
    sign_in_as(monkeypatch, "victim-google-id", "victim@example.com")

    response = await async_client.post("/api/v1/auth/google", json={"id_token": "token"})

    assert response.status_code == 409, response.text
    assert squatter.google_id is None


async def test_google_sign_in_returns_409_when_the_account_uses_another_google_account(
    async_client, async_session, monkeypatch
):
    owner = await make_async_user(
        async_session,
        email="owner@example.com",
        email_verified_at=now_utc(),
        google_id="first-google-id",
    )
    sign_in_as(monkeypatch, "second-google-id", "owner@example.com")

    response = await async_client.post("/api/v1/auth/google", json={"id_token": "token"})

    assert response.status_code == 409, response.text
    assert owner.google_id == "first-google-id"


async def test_google_sign_in_creates_an_account_with_a_confirmed_email(
    async_client, async_session, monkeypatch
):
    sign_in_as(monkeypatch, "new-google-id", "new@example.com")

    response = await async_client.post("/api/v1/auth/google", json={"id_token": "token"})

    assert response.status_code == 200, response.text
    created = await async_session.get(User, response.json()["data"]["user"]["id"])
    assert created.email == "new@example.com"
    assert created.email_verified_at is not None


async def test_google_sign_in_returns_401_and_creates_nothing_for_the_admin_console(
    async_client, async_session, monkeypatch
):
    sign_in_as(monkeypatch, "stranger-google-id", "stranger@example.com")
    users_before = await count_users(async_session)

    response = await async_client.post(
        "/api/v1/auth/google", json={"id_token": "token", "create_account": False}
    )

    assert response.status_code == 401, response.text
    assert await count_users(async_session) == users_before


async def test_google_sign_in_links_a_confirmed_admin_from_the_admin_console(
    async_client, async_session, monkeypatch
):
    admin = await make_async_user(
        async_session,
        UserRole.WARD_ADMIN,
        email="admin@example.com",
        email_verified_at=now_utc(),
    )
    sign_in_as(monkeypatch, "admin-google-id", "admin@example.com")

    response = await async_client.post(
        "/api/v1/auth/google", json={"id_token": "token", "create_account": False}
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"]["user"]["id"] == str(admin.id)
    assert admin.google_id == "admin-google-id"


async def test_profile_email_change_clears_the_confirmation(async_client, async_session):
    user = await make_async_user(
        async_session, email="old@example.com", email_verified_at=now_utc()
    )

    response = await async_client.patch(
        "/api/v1/me", json={"email": "new@example.com"}, headers=auth_header(user)
    )

    assert response.status_code == 200, response.text
    assert user.email_verified_at is None


@pytest.mark.parametrize(("delivery", "is_confirmed"), [("email", True), ("sms", False)])
async def test_email_code_sign_in_confirms_the_email_only_when_codes_go_by_email(
    async_client, async_session, monkeypatch, delivery, is_confirmed
):
    monkeypatch.setattr(settings, "OTP_DELIVERY", delivery)
    monkeypatch.setattr(settings, "OTP_ECHO_IN_RESPONSE", True)
    user = await make_async_user(async_session, email="reader@example.com")

    sent = await async_client.post("/api/v1/auth/send-otp", json={"phone": user.phone})
    assert sent.status_code == 200, sent.text
    verified = await async_client.post(
        "/api/v1/auth/verify-otp",
        json={"phone": user.phone, "code": sent.json()["data"]["dev_otp"]},
    )

    assert verified.status_code == 200, verified.text
    assert (user.email_verified_at is not None) is is_confirmed


def test_google_token_audience_includes_the_ios_client(monkeypatch):
    monkeypatch.setattr(settings, "GOOGLE_AUTH_BACKEND", "google")
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "web-client")
    monkeypatch.setattr(settings, "GOOGLE_IOS_CLIENT_ID", "ios-client")
    seen: dict = {}

    def fake_verify(token, request, audience):
        seen["audience"] = audience
        return {"sub": "g-1", "email": "a@example.com", "email_verified": True}

    monkeypatch.setattr("google.oauth2.id_token.verify_oauth2_token", fake_verify)

    account = google_auth_client.verify_google_id_token("token")

    assert seen["audience"] == ["web-client", "ios-client"]
    assert account["google_id"] == "g-1"

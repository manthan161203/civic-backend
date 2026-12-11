"""Tokens and sessions: type confusion, the session cutoff, password changes and worker activation."""

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.constants.enums import UserRole
from app.core.security import (
    ACCESS_TOKEN_TYPE,
    create_access_token,
    decode_access_token,
    hash_password,
)
from app.core.time import now_utc
from app.models.refresh_token_model import RefreshToken
from app.services.token_service import issue_token_pair
from tests.conftest import auth_header
from tests.support.async_db import make_async_user

pytest_plugins = ["tests.support.async_db"]

OLD_PASSWORD = "OldPassw0rd!"  # pragma: allowlist secret
NEW_PASSWORD = "NewPassw0rd!"  # pragma: allowlist secret
TEMP_PASSWORD = "TempPassw0rd!"  # pragma: allowlist secret
WRONG_PASSWORD = "Wrong-1234"  # pragma: allowlist secret


async def count_live_refresh_tokens(async_session, user_id) -> int:
    return await async_session.scalar(
        select(func.count())
        .select_from(RefreshToken)
        .where(RefreshToken.user_id == user_id, RefreshToken.is_revoked.is_(False))
    )


def test_access_token_carries_type_claim_and_sub_second_iat():
    payload = decode_access_token(create_access_token({"sub": str(uuid.uuid4())}))

    assert payload is not None
    assert payload["type"] == ACCESS_TOKEN_TYPE
    # Fractional: a whole-second iat made the token issued right after a
    # password reset look older than the reset's cutoff.
    assert isinstance(payload["iat"], float)


@pytest.mark.asyncio
async def test_refresh_token_is_rejected_as_access_token(async_client, async_session):
    """A stolen refresh token must not work as a 30-day access token."""
    citizen = await make_async_user(async_session)
    tokens = issue_token_pair(async_session, citizen.id)
    await async_session.flush()

    response = await async_client.get(
        "/api/v1/me", headers={"Authorization": f"Bearer {tokens.refresh_token}"}
    )

    assert response.status_code == 401


@pytest.mark.asyncio
async def test_access_token_still_works(async_client, async_session):
    citizen = await make_async_user(async_session)

    response = await async_client.get("/api/v1/me", headers=auth_header(citizen))

    assert response.status_code == 200
    assert response.json()["data"]["id"] == str(citizen.id)


@pytest.mark.asyncio
async def test_garbage_token_is_rejected(async_client):
    response = await async_client.get("/api/v1/me", headers={"Authorization": "Bearer not.a.jwt"})

    assert response.status_code == 401


@pytest.mark.asyncio
async def test_tokens_valid_from_retires_existing_access_tokens(async_client, async_session):
    citizen = await make_async_user(async_session)
    header = auth_header(citizen)
    assert (await async_client.get("/api/v1/me", headers=header)).status_code == 200

    citizen.tokens_valid_from = now_utc() + timedelta(seconds=1)
    await async_session.flush()

    assert (await async_client.get("/api/v1/me", headers=header)).status_code == 401


@pytest.mark.asyncio
async def test_password_change_revokes_all_sessions(async_client, async_session):
    """An attacker's stolen refresh token must stop working when the victim changes password."""
    user = await make_async_user(async_session, password_hash=hash_password(OLD_PASSWORD))
    stolen = issue_token_pair(async_session, user.id)
    await async_session.flush()
    assert await count_live_refresh_tokens(async_session, user.id) == 1

    response = await async_client.post(
        "/api/v1/auth/change-password",
        headers=auth_header(user),
        json={
            "current_password": OLD_PASSWORD,
            "new_password": NEW_PASSWORD,
            "confirm_password": NEW_PASSWORD,
        },
    )
    refreshed = await async_client.post(
        "/api/v1/auth/refresh", json={"refresh_token": stolen.refresh_token}
    )

    assert response.status_code == 200, response.text
    assert user.tokens_valid_from is not None
    assert refreshed.status_code == 401
    # Only the pair just issued to the caller is left.
    assert await count_live_refresh_tokens(async_session, user.id) == 1


async def _change_password(async_client, headers: dict, **fields):
    return await async_client.post(
        "/api/v1/auth/change-password",
        headers=headers,
        json={"new_password": NEW_PASSWORD, "confirm_password": NEW_PASSWORD, **fields},
    )


@pytest.mark.asyncio
async def test_change_password_returns_working_tokens_and_ends_old_access_tokens_on_first_sign_in(
    async_client, async_session
):
    """B39: a worker who set their password was signed out with no message."""
    worker = await make_async_user(
        async_session,
        UserRole.WORKER,
        password_hash=hash_password(TEMP_PASSWORD),
        must_change_password=True,
        invitation_sent_at=now_utc(),
    )
    old_header = auth_header(worker)

    response = await _change_password(async_client, old_header)

    assert response.status_code == 200, response.text
    tokens = response.json()["data"]
    assert tokens["must_change_password"] is False
    me = await async_client.get(
        "/api/v1/me", headers={"Authorization": f"Bearer {tokens['access_token']}"}
    )
    assert me.status_code == 200, me.text
    assert me.json()["data"]["must_change_password"] is False
    assert (await async_client.get("/api/v1/me", headers=old_header)).status_code == 401
    login = await async_client.post(
        "/api/v1/auth/login", json={"identifier": worker.phone, "password": NEW_PASSWORD}
    )
    assert login.status_code == 200, login.text


@pytest.mark.asyncio
async def test_change_password_sets_cookies_and_blanks_tokens_in_cookie_mode(
    async_client, async_session
):
    user = await make_async_user(async_session, password_hash=hash_password(OLD_PASSWORD))

    response = await _change_password(
        async_client,
        {**auth_header(user), "X-Auth-Mode": "cookie"},
        current_password=OLD_PASSWORD,
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"]["access_token"] == ""
    cookie_names = {header.split("=", 1)[0] for header in response.headers.get_list("set-cookie")}
    assert {"civic_access", "civic_refresh", "civic_csrf"} <= cookie_names


@pytest.mark.asyncio
async def test_change_password_sets_a_first_password_without_current_for_a_code_only_account(
    async_client, async_session
):
    """C8 / B72: an account that signs in by code or Google had no way to get a password."""
    admin = await make_async_user(async_session, UserRole.WARD_ADMIN, password_hash=None)
    before = await async_client.get("/api/v1/me", headers=auth_header(admin))

    response = await _change_password(async_client, auth_header(admin))

    assert before.json()["data"]["has_password"] is False
    assert "password_hash" not in before.json()["data"]
    assert response.status_code == 200, response.text
    assert response.json()["data"]["user"]["has_password"] is True
    login = await async_client.post(
        "/api/v1/auth/login", json={"identifier": admin.phone, "password": NEW_PASSWORD}
    )
    assert login.status_code == 200, login.text


@pytest.mark.asyncio
async def test_change_password_returns_400_without_current_password_when_one_is_set(
    async_client, async_session
):
    user = await make_async_user(async_session, password_hash=hash_password(OLD_PASSWORD))

    missing = await _change_password(async_client, auth_header(user))
    wrong = await _change_password(async_client, auth_header(user), current_password=WRONG_PASSWORD)

    assert missing.status_code == 400
    assert wrong.status_code == 400
    assert missing.json()["message"] == "Current password is incorrect"


@pytest.mark.asyncio
async def test_deactivated_worker_cannot_self_reactivate(async_client, async_session):
    """Deactivation clears the invitation, so the old temporary password cannot revive the account."""
    worker = await make_async_user(
        async_session,
        UserRole.WORKER,
        password_hash=hash_password(TEMP_PASSWORD),
        is_active=False,
        must_change_password=True,
        invitation_sent_at=None,
    )

    response = await async_client.post(
        "/api/v1/auth/login", json={"identifier": worker.phone, "password": TEMP_PASSWORD}
    )

    assert response.status_code == 403
    assert worker.is_active is False


@pytest.mark.asyncio
async def test_pending_worker_with_live_invitation_can_activate(async_client, async_session):
    worker = await make_async_user(
        async_session,
        UserRole.WORKER,
        password_hash=hash_password(TEMP_PASSWORD),
        is_active=False,
        must_change_password=True,
        invitation_sent_at=now_utc(),
    )

    response = await async_client.post(
        "/api/v1/auth/login", json={"identifier": worker.phone, "password": TEMP_PASSWORD}
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"]["must_change_password"] is True
    assert worker.is_active is True

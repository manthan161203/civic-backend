"""The admin console signs in with httpOnly cookies and a CSRF token; mobile keeps bearer tokens.

A client that sends ``X-Auth-Mode: cookie`` gets its tokens only in cookies a page script cannot
read. Every write it makes must echo the readable CSRF cookie in ``X-CSRF-Token``, so another
site that makes the browser send the cookies is refused.
"""

import pytest

from app.core.config import Settings, collect_problems

from app.constants.auth import (
    ACCESS_COOKIE,
    AUTH_MODE_HEADER,
    COOKIE_AUTH_MODE,
    CSRF_COOKIE,
    CSRF_HEADER,
    REFRESH_COOKIE,
)
from app.core.security import hash_password
from tests.support.async_db import make_async_user

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio

TEST_PASSWORD = "Str0ng-pass!"  # pragma: allowlist secret
COOKIE_MODE = {AUTH_MODE_HEADER: COOKIE_AUTH_MODE}
LOGIN = "/api/v1/auth/login"
REFRESH = "/api/v1/auth/refresh"
LOGOUT = "/api/v1/auth/logout"
PROFILE = "/api/v1/me"


async def _sign_in(async_client, async_session, headers=None):
    await make_async_user(
        async_session, email="console@example.com", password_hash=hash_password(TEST_PASSWORD)
    )
    await async_session.commit()
    credentials = {"identifier": "console@example.com", "password": TEST_PASSWORD}
    return await async_client.post(LOGIN, json=credentials, headers=headers or {})


def _set_cookie_headers(response) -> list[str]:
    return response.headers.get_list("set-cookie")


async def test_cookie_sign_in_sets_httponly_cookies_and_blanks_the_body_tokens(
    async_client, async_session
):
    response = await _sign_in(async_client, async_session, COOKIE_MODE)

    assert response.status_code == 200, response.text
    tokens = response.json()["data"]
    assert tokens["access_token"] == ""
    assert tokens["refresh_token"] == ""
    set_cookies = {header.split("=", 1)[0]: header for header in _set_cookie_headers(response)}
    assert "HttpOnly" in set_cookies[ACCESS_COOKIE]
    assert "HttpOnly" in set_cookies[REFRESH_COOKIE]
    assert "Path=/api/v1/auth" in set_cookies[REFRESH_COOKIE]
    assert "HttpOnly" not in set_cookies[CSRF_COOKIE]


async def test_bearer_sign_in_is_unchanged_without_the_cookie_header(async_client, async_session):
    response = await _sign_in(async_client, async_session)

    assert response.status_code == 200, response.text
    tokens = response.json()["data"]
    assert tokens["access_token"] and tokens["refresh_token"]
    assert _set_cookie_headers(response) == []
    profile = await async_client.get(
        PROFILE, headers={"Authorization": f"Bearer {tokens['access_token']}"}
    )
    assert profile.status_code == 200, profile.text


async def test_a_cookie_read_needs_no_csrf_token(async_client, async_session):
    await _sign_in(async_client, async_session, COOKIE_MODE)

    response = await async_client.get(PROFILE)

    assert response.status_code == 200, response.text


async def test_a_cookie_write_returns_403_without_the_csrf_token(async_client, async_session):
    await _sign_in(async_client, async_session, COOKIE_MODE)

    missing = await async_client.patch(PROFILE, json={"name": "New Name"})
    wrong = await async_client.patch(
        PROFILE, json={"name": "New Name"}, headers={CSRF_HEADER: "not-the-token"}
    )

    assert missing.status_code == 403, missing.text
    assert wrong.status_code == 403, wrong.text


async def test_a_cookie_write_passes_with_the_csrf_token(async_client, async_session):
    await _sign_in(async_client, async_session, COOKIE_MODE)
    csrf = async_client.cookies[CSRF_COOKIE]

    response = await async_client.patch(
        PROFILE, json={"name": "New Name"}, headers={CSRF_HEADER: csrf}
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"]["name"] == "New Name"


async def test_no_token_and_no_cookie_returns_401(async_client):
    response = await async_client.get(PROFILE)

    assert response.status_code == 401, response.text


async def test_refresh_reads_the_refresh_cookie_and_sets_new_cookies(async_client, async_session):
    await _sign_in(async_client, async_session, COOKIE_MODE)
    old_access = async_client.cookies[ACCESS_COOKIE]
    csrf = async_client.cookies[CSRF_COOKIE]

    response = await async_client.post(REFRESH, headers={**COOKIE_MODE, CSRF_HEADER: csrf})

    assert response.status_code == 200, response.text
    assert response.json()["data"]["access_token"] == ""
    assert async_client.cookies[ACCESS_COOKIE] != old_access
    assert (await async_client.get(PROFILE)).status_code == 200


async def test_refresh_from_the_cookie_returns_403_without_the_csrf_token(
    async_client, async_session
):
    await _sign_in(async_client, async_session, COOKIE_MODE)

    response = await async_client.post(REFRESH, headers=COOKIE_MODE)

    assert response.status_code == 403, response.text


async def test_logout_clears_the_cookies_and_ends_the_session(async_client, async_session):
    await _sign_in(async_client, async_session, COOKIE_MODE)
    refresh_cookie = async_client.cookies[REFRESH_COOKIE]
    csrf = async_client.cookies[CSRF_COOKIE]

    response = await async_client.post(LOGOUT, headers={**COOKIE_MODE, CSRF_HEADER: csrf})

    assert response.status_code == 200, response.text
    assert ACCESS_COOKIE not in async_client.cookies
    assert REFRESH_COOKIE not in async_client.cookies
    reused = await async_client.post(REFRESH, json={"refresh_token": refresh_cookie})
    assert reused.status_code == 401, reused.text


def _cookie_problems(**fields) -> list[str]:
    return [
        problem
        for problem in collect_problems(Settings(**fields), runtime=False)
        if "AUTH_COOKIE" in problem
    ]


async def test_cookies_are_secure_by_default_only_in_production():
    assert Settings(ENVIRONMENT="production").auth_cookie_secure is True
    assert Settings(ENVIRONMENT="development").auth_cookie_secure is False


async def test_startup_refuses_insecure_cookies_in_production():
    assert _cookie_problems(ENVIRONMENT="production", AUTH_COOKIE_SECURE=False)
    assert not _cookie_problems(ENVIRONMENT="production")
    assert not _cookie_problems(ENVIRONMENT="production", AUTH_COOKIE_SAMESITE="none")

"""Sign-in cookies for the admin console: the tokens in httpOnly cookies, not in page scripts.

A browser client asks for them with ``X-Auth-Mode: cookie`` on a sign-in, refresh or
sign-out. It then gets ``civic_access`` (httpOnly, every path), ``civic_refresh`` (httpOnly,
only ``/api/v1/auth``) and ``civic_csrf`` (readable, echoed in ``X-CSRF-Token`` on writes, see
``app.core.deps``), and the token fields of the body are blank. Mobile clients never send the
header and keep bearer tokens.
"""

import hmac
import secrets
from typing import Optional

from fastapi import HTTPException, Request, Response, status

from app.constants.auth import (
    ACCESS_COOKIE,
    AUTH_MODE_HEADER,
    COOKIE_AUTH_MODE,
    CSRF_COOKIE,
    CSRF_HEADER,
    REFRESH_COOKIE,
    REFRESH_COOKIE_PATH,
)
from app.core.config import settings
from app.schemas.auth_schemas import TokenResponse
from app.services.token_service import REFRESH_TOKEN_EXPIRE_DAYS

SECONDS_PER_DAY = 86400
CSRF_TOKEN_BYTES = 32


def wants_cookies(request: Request) -> bool:
    return request.headers.get(AUTH_MODE_HEADER, "").lower() == COOKIE_AUTH_MODE


def _cookie_options() -> dict:
    return {
        "secure": settings.auth_cookie_secure,
        "samesite": settings.AUTH_COOKIE_SAMESITE,
        "domain": settings.AUTH_COOKIE_DOMAIN or None,
    }


def deliver_tokens(request: Request, response: Response, tokens: TokenResponse) -> TokenResponse:
    """The body to send: unchanged for bearer clients; for cookie clients the tokens go into
    cookies and their body fields are blank."""
    if not wants_cookies(request):
        return tokens
    refresh_seconds = REFRESH_TOKEN_EXPIRE_DAYS * SECONDS_PER_DAY
    response.set_cookie(
        ACCESS_COOKIE,
        tokens.access_token,
        max_age=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        httponly=True,
        path="/",
        **_cookie_options(),
    )
    response.set_cookie(
        REFRESH_COOKIE,
        tokens.refresh_token,
        max_age=refresh_seconds,
        httponly=True,
        path=REFRESH_COOKIE_PATH,
        **_cookie_options(),
    )
    response.set_cookie(
        CSRF_COOKIE,
        secrets.token_urlsafe(CSRF_TOKEN_BYTES),
        max_age=refresh_seconds,
        httponly=False,
        path="/",
        **_cookie_options(),
    )
    return tokens.model_copy(update={"access_token": "", "refresh_token": ""})


def clear_auth_cookies(response: Response) -> None:
    options = _cookie_options()
    response.delete_cookie(ACCESS_COOKIE, path="/", **options)
    response.delete_cookie(REFRESH_COOKIE, path=REFRESH_COOKIE_PATH, **options)
    response.delete_cookie(CSRF_COOKIE, path="/", **options)


def refresh_token_from(request: Request, body_token: Optional[str]) -> str:
    """The refresh token in the body, or else the refresh cookie, with the CSRF check a
    cookie needs; 401 when there is neither."""
    if body_token:
        return body_token
    token = request.cookies.get(REFRESH_COOKIE)
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
    sent = request.headers.get(CSRF_HEADER, "")
    expected = request.cookies.get(CSRF_COOKIE, "")
    if not sent or not expected or not hmac.compare_digest(sent, expected):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="CSRF check failed")
    return token

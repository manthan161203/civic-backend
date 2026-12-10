"""Responses a browser can read, and a request id that cannot smuggle text into the logs.

Before this, a 413 (body too large) and a 429 from the default rate limit were answered
outside the CORS middleware, so the admin console saw a CORS failure instead of the real
error; and any X-Request-ID the client sent was echoed and logged as given.
"""

import logging

import pytest

from app.core.config import settings
from app.core.logger import get_logger

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio


def _origin() -> str:
    allowed = [origin for origin in settings.cors_origin_list if origin != "*"]
    return allowed[0] if allowed else "http://localhost:3000"


async def test_a_too_large_body_answers_with_cors_headers(async_client):
    origin = _origin()

    response = await async_client.post(
        "/api/v1/auth/login",
        content=b"x" * (settings.MAX_BODY_SIZE + 1),
        headers={"Origin": origin, "Content-Type": "application/json"},
    )

    assert response.status_code == 413
    # The test app allows every origin ("*"); a configured one is echoed instead.
    assert response.headers.get("access-control-allow-origin") in (origin, "*")


@pytest.mark.parametrize(
    ("sent", "kept"),
    [
        ("abc12345-client-id", True),
        ("x" * 65, False),
        ("evil\nINFO forged line", False),
        ("short", False),
    ],
)
async def test_a_request_id_is_kept_only_when_it_is_plain_and_short(async_client, sent, kept):
    response = await async_client.get("/health/live", headers={"X-Request-ID": sent})

    echoed = response.headers["x-request-id"]
    assert (echoed == sent) is kept
    assert len(echoed) <= 64 and "\n" not in echoed


async def test_log_lines_never_carry_a_phone_number(caplog):
    logger = get_logger("test.masking")
    logger.propagate = True
    caplog.set_level(logging.INFO, logger="test.masking")

    logger.info("Sending to %s and %s", "+919876543210", "someone@example.com")

    assert "9876543210" not in caplog.text
    assert "someone@example.com" not in caplog.text
    assert "[email]" in caplog.text

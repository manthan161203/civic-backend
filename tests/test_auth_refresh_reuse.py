"""A rotated refresh token that comes back later was copied: every session of its user ends.

Before this, a rotated token was only refused, so whoever copied it got a 401 and the owner
never learned; now the copy and every other session stop working. A second refresh within the
grace period (two tabs at once) and a token from a sign-out are only refused.
"""

from datetime import timedelta

import pytest
from sqlalchemy import func, select, update

from app.constants.auth import REFRESH_REUSE_GRACE_SECONDS
from app.core.time import now_utc
from app.models.refresh_token_model import RefreshToken
from app.models.user_model import User
from app.services.token_service import hash_refresh_token, issue_token_pair
from tests.support.async_db import make_async_user

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio

REFRESH = "/api/v1/auth/refresh"


async def _signed_in(async_session):
    user = await make_async_user(async_session, fcm_token="device-token")
    tokens = issue_token_pair(async_session, user.id)
    await async_session.commit()
    return user.id, tokens.refresh_token


async def _refresh(async_client, refresh_token):
    return await async_client.post(REFRESH, json={"refresh_token": refresh_token})


async def _live_tokens(async_session, user_id):
    return await async_session.scalar(
        select(func.count())
        .select_from(RefreshToken)
        .where(RefreshToken.user_id == user_id, RefreshToken.is_revoked.is_(False))
    )


async def _age_rotation(async_session, refresh_token, seconds):
    await async_session.execute(
        update(RefreshToken)
        .where(RefreshToken.token_hash == hash_refresh_token(refresh_token))
        .values(rotated_at=now_utc() - timedelta(seconds=seconds))
    )
    await async_session.commit()


async def test_a_rotated_token_reused_later_ends_every_session(async_client, async_session):
    user_id, first = await _signed_in(async_session)
    rotated = await _refresh(async_client, first)
    assert rotated.status_code == 200, rotated.text
    await _age_rotation(async_session, first, REFRESH_REUSE_GRACE_SECONDS + 5)

    reused = await _refresh(async_client, first)

    assert reused.status_code == 401
    assert await _live_tokens(async_session, user_id) == 0
    new_refresh = rotated.json()["data"]["refresh_token"]
    assert (await _refresh(async_client, new_refresh)).status_code == 401
    user = await async_session.get(User, user_id, populate_existing=True)
    assert user.fcm_token is None
    assert user.tokens_valid_from is not None


async def test_a_second_refresh_within_the_grace_is_only_refused(async_client, async_session):
    user_id, first = await _signed_in(async_session)
    rotated = await _refresh(async_client, first)

    again = await _refresh(async_client, first)

    assert again.status_code == 401
    assert await _live_tokens(async_session, user_id) == 1
    assert (
        await _refresh(async_client, rotated.json()["data"]["refresh_token"])
    ).status_code == 200


async def test_a_signed_out_token_presented_again_is_not_reuse(async_client, async_session):
    user_id, first = await _signed_in(async_session)
    other_device = issue_token_pair(async_session, user_id)
    await async_session.commit()
    await async_client.post("/api/v1/auth/logout", json={"refresh_token": first})

    again = await _refresh(async_client, first)

    assert again.status_code == 401
    assert (await _refresh(async_client, other_device.refresh_token)).status_code == 200


async def test_rotation_records_when_it_happened(async_client, async_session):
    _, first = await _signed_in(async_session)

    await _refresh(async_client, first)

    rotated_at = await async_session.scalar(
        select(RefreshToken.rotated_at).where(RefreshToken.token_hash == hash_refresh_token(first))
    )
    assert rotated_at is not None

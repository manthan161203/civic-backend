"""Passwords on argon2-cffi and tokens on PyJWT, replacing passlib and python-jose.

Hashes passlib wrote are the same Argon2id format and still verify; one made with passlib's
parameters is redone with argon2-cffi's at the next password sign-in. Tokens keep their
fractional ``iat`` and their type check.
"""

import pytest
from argon2 import PasswordHasher
from sqlalchemy import select

from app.core.security import (
    create_access_token,
    decode_access_token,
    hash_password,
    password_needs_rehash,
    verify_password,
)
from app.models.user_model import User
from tests.support.async_db import make_async_user

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio

# passlib 1.7's argon2 defaults: what every stored hash was made with before this change.
PASSLIB_HASHER = PasswordHasher(time_cost=2, memory_cost=102400, parallelism=8)
TEST_PASSWORD = "Str0ng-pass!"  # pragma: allowlist secret


async def test_a_passlib_hash_still_verifies_and_needs_a_rehash():
    old_hash = PASSLIB_HASHER.hash("correct horse")

    assert verify_password("correct horse", old_hash) is True
    assert verify_password("wrong", old_hash) is False
    assert password_needs_rehash(old_hash) is True
    assert password_needs_rehash(hash_password("x")) is False


async def test_a_value_that_is_not_a_hash_never_verifies():
    assert verify_password("anything", "not-a-hash") is False
    assert password_needs_rehash("not-a-hash") is True


async def test_password_sign_in_redoes_a_passlib_hash(async_client, async_session):
    old_hash = PASSLIB_HASHER.hash(TEST_PASSWORD)
    user = await make_async_user(async_session, email="old@example.com", password_hash=old_hash)

    credentials = {"identifier": "old@example.com", "password": TEST_PASSWORD}
    response = await async_client.post("/api/v1/auth/login", json=credentials)

    assert response.status_code == 200, response.text
    stored = await async_session.scalar(
        select(User.password_hash)
        .where(User.id == user.id)
        .execution_options(populate_existing=True)
    )
    assert stored != old_hash
    assert password_needs_rehash(stored) is False
    assert verify_password(TEST_PASSWORD, stored) is True


async def test_an_access_token_round_trips_with_a_fractional_iat():
    token = create_access_token({"sub": "a6a4f0e2-0000-4000-8000-000000000001"})

    claims = decode_access_token(token)

    assert claims["sub"] == "a6a4f0e2-0000-4000-8000-000000000001"
    assert isinstance(claims["iat"], float)
    assert decode_access_token(token + "x") is None

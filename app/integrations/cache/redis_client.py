"""A small JSON cache in Redis for reads many people make (ward health, the public leaderboard).

Without ``REDIS_URL`` the cache is off and every call computes the value. Values expire
after their TTL and nothing is invalidated on write, so only cache what may be that
stale. A Redis error never fails a request: the value is computed and the error logged.
"""

import json
from collections.abc import Awaitable, Callable
from typing import Any, Optional

import redis
import redis.asyncio as redis_asyncio

from app.core.config import settings
from app.core.logger import get_logger

logger = get_logger(__name__)

KEY_PREFIX = "civic:cache:"
# A cache lookup must never make a request noticeably slower than computing the value.
REDIS_TIMEOUT_SECONDS = 0.5

_async_client: Optional[redis_asyncio.Redis] = None
_sync_client: Optional[redis.Redis] = None


def reset_clients() -> None:
    """Forget the clients, so the next call reads ``settings.REDIS_URL`` again (tests)."""
    global _async_client, _sync_client
    _async_client = None
    _sync_client = None


def _get_async_client() -> Optional[redis_asyncio.Redis]:
    global _async_client
    if settings.REDIS_URL and _async_client is None:
        _async_client = redis_asyncio.Redis.from_url(
            settings.REDIS_URL,
            socket_timeout=REDIS_TIMEOUT_SECONDS,
            socket_connect_timeout=REDIS_TIMEOUT_SECONDS,
        )
    return _async_client


def _get_sync_client() -> Optional[redis.Redis]:
    global _sync_client
    if settings.REDIS_URL and _sync_client is None:
        _sync_client = redis.Redis.from_url(
            settings.REDIS_URL,
            socket_timeout=REDIS_TIMEOUT_SECONDS,
            socket_connect_timeout=REDIS_TIMEOUT_SECONDS,
        )
    return _sync_client


async def get_or_compute(name: str, ttl_seconds: int, compute: Callable[[], Awaitable[Any]]) -> Any:
    """The cached JSON value for ``name``, or ``await compute()`` stored for ``ttl_seconds``."""
    client = _get_async_client()
    if client is None:
        return await compute()
    key = KEY_PREFIX + name
    try:
        cached = await client.get(key)
        if cached is not None:
            return json.loads(cached)
    except redis.RedisError as error:
        logger.warning("Cache read failed for %s: %s", name, error)
        return await compute()
    value = await compute()
    try:
        await client.set(key, json.dumps(value), ex=ttl_seconds)
    except redis.RedisError as error:
        logger.warning("Cache write failed for %s: %s", name, error)
    return value


def get_or_compute_sync(name: str, ttl_seconds: int, compute: Callable[[], Any]) -> Any:
    """The same as :func:`get_or_compute`, for the legacy sync routes."""
    client = _get_sync_client()
    if client is None:
        return compute()
    key = KEY_PREFIX + name
    try:
        cached = client.get(key)
        if cached is not None:
            return json.loads(cached)
    except redis.RedisError as error:
        logger.warning("Cache read failed for %s: %s", name, error)
        return compute()
    value = compute()
    try:
        client.set(key, json.dumps(value), ex=ttl_seconds)
    except redis.RedisError as error:
        logger.warning("Cache write failed for %s: %s", name, error)
    return value


async def delete_cached(name: str) -> None:
    """Forget one cached value."""
    client = _get_async_client()
    if client is not None:
        await client.delete(KEY_PREFIX + name)


async def try_acquire_slot(name: str, hold_ms: int) -> Optional[bool]:
    """Claim ``name`` for ``hold_ms`` across every process: True if claimed, False if someone
    holds it, None without Redis (the caller falls back to a per-process limit)."""
    client = _get_async_client()
    if client is None:
        return None
    try:
        return bool(await client.set(KEY_PREFIX + "slot:" + name, "1", nx=True, px=hold_ms))
    except redis.RedisError as error:
        logger.warning("Slot claim failed for %s: %s", name, error)
        return None

"""Rate limits shared through Redis and keyed by user; reads many people make cached briefly.

Rate limits used to live in each worker process's memory, so two API workers allowed
twice the configured rate, and every request was counted by client address, so a
crowd behind one carrier NAT shared one bucket while one user with two networks got
two. Ward health and the public leaderboard were computed afresh for every request.
"""

import os
import uuid

import pytest
from limits import parse
from starlette.requests import Request

from app.core.config import settings
from app.core.rate_limit import build_limiter, rate_limit_key
from app.core.security import create_access_token
from app.integrations.cache import redis_client
from app.services import issue_query_service
from app.services.ward_health_service import WardStats

TEST_REDIS_URL = os.environ.get("TEST_REDIS_URL", "")
needs_redis = pytest.mark.skipif(not TEST_REDIS_URL, reason="TEST_REDIS_URL is not set")


def _request(client_address: str, user_id: str | None = None) -> Request:
    headers = []
    if user_id is not None:
        token = create_access_token({"sub": user_id})
        headers.append((b"authorization", f"Bearer {token}".encode()))
    return Request(
        {"type": "http", "headers": headers, "client": (client_address, 1234), "path": "/"}
    )


def test_rate_limit_counts_a_signed_in_user_wherever_they_connect_from():
    user_id = str(uuid.uuid4())

    assert rate_limit_key(_request("10.0.0.1", user_id)) == rate_limit_key(
        _request("10.0.0.2", user_id)
    )
    assert rate_limit_key(_request("10.0.0.1", user_id)) != rate_limit_key(
        _request("10.0.0.1", str(uuid.uuid4()))
    )


def test_rate_limit_counts_anonymous_requests_and_bad_tokens_by_address():
    anonymous = rate_limit_key(_request("10.0.0.9"))
    bad_token = Request(
        {
            "type": "http",
            "headers": [(b"authorization", b"Bearer not-a-token")],
            "client": ("10.0.0.9", 1234),
            "path": "/",
        }
    )

    assert anonymous == rate_limit_key(bad_token)
    assert "10.0.0.9" in anonymous


@needs_redis
def test_two_api_workers_sharing_redis_enforce_one_limit():
    limit = parse("2/minute")
    key = f"test-{uuid.uuid4()}"
    first_worker = build_limiter(TEST_REDIS_URL)
    second_worker = build_limiter(TEST_REDIS_URL)

    assert first_worker.limiter.hit(limit, key)
    assert second_worker.limiter.hit(limit, key)
    assert not first_worker.limiter.hit(limit, key)


@pytest.fixture
def redis_cache(monkeypatch):
    monkeypatch.setattr(settings, "REDIS_URL", TEST_REDIS_URL)
    redis_client.reset_clients()
    yield
    redis_client.reset_clients()


@needs_redis
@pytest.mark.asyncio
async def test_ward_health_is_computed_once_a_minute_not_on_every_request(redis_cache, monkeypatch):
    computed = 0

    async def count_stats(session, ward_name, *, days):
        nonlocal computed
        computed += 1
        return WardStats(
            total_issues=4,
            open_issues=1,
            resolved_issues=3,
            average_resolution_hours=10.0,
            average_rating=4.0,
        )

    monkeypatch.setattr(issue_query_service, "find_ward_stats", count_stats)
    ward = f"Ward {uuid.uuid4()}"

    first = await issue_query_service.get_ward_health(None, ward, days=30)
    second = await issue_query_service.get_ward_health(None, ward, days=30)

    assert computed == 1
    assert first == second
    await redis_client.delete_cached(f"ward-health:{ward}:30")


@pytest.mark.asyncio
async def test_without_redis_the_cache_computes_every_time(monkeypatch):
    monkeypatch.setattr(settings, "REDIS_URL", None)
    redis_client.reset_clients()
    computed = 0

    async def compute():
        nonlocal computed
        computed += 1
        return {"value": computed}

    await redis_client.get_or_compute("anything", 60, compute)
    await redis_client.get_or_compute("anything", 60, compute)

    assert computed == 2

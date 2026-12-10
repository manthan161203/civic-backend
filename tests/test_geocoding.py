"""/api/v1/locations/geocode and /reverse-geocode: one provider call per address, paced, and a
failure that is never cached. A fake geocoder stands in for Nominatim."""

import os
import time
import uuid

import pytest

from app.core.config import settings
from app.core.exceptions import ServiceUnavailableError
from app.integrations.cache import redis_client
from app.integrations.geocoding.places import GeocodingUnavailableError, Place
from app.services import geocoding_service
from tests.conftest import auth_header
from tests.support.async_db import make_async_user

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio

TEST_REDIS_URL = os.environ.get("TEST_REDIS_URL", "")
needs_redis = pytest.mark.skipif(not TEST_REDIS_URL, reason="TEST_REDIS_URL is not set")

NAVRANGPURA = Place(
    display_name="Navrangpura, Ahmedabad, Gujarat, India",
    latitude=23.0365,
    longitude=72.5611,
    locality="Navrangpura",
    district="Ahmedabad",
    state="Gujarat",
)


class FakeGeocoder:
    min_interval_seconds = 0.0

    def __init__(self):
        # A fresh name per test keeps cached results from leaking between tests.
        self.name = f"fake-{uuid.uuid4().hex[:8]}"
        self.search_calls = 0
        self.reverse_calls = 0
        self.failures_left = 0
        self.places = [NAVRANGPURA]

    async def search(self, query, limit):
        self.search_calls += 1
        if self.failures_left:
            self.failures_left -= 1
            raise GeocodingUnavailableError("provider down")
        return self.places[:limit]

    async def reverse(self, latitude, longitude):
        self.reverse_calls += 1
        return self.places[0] if self.places else None


@pytest.fixture
def geocoder(monkeypatch):
    fake = FakeGeocoder()
    monkeypatch.setattr(geocoding_service, "get_geocoder", lambda: fake)
    monkeypatch.setattr(settings, "REDIS_URL", None)
    redis_client.reset_clients()
    yield fake
    redis_client.reset_clients()


@pytest.fixture
def redis_cache(monkeypatch, geocoder):
    monkeypatch.setattr(settings, "REDIS_URL", TEST_REDIS_URL)
    redis_client.reset_clients()
    yield geocoder
    redis_client.reset_clients()


async def test_geocode_returns_places_in_the_envelope(async_client, async_session, geocoder):
    citizen = await make_async_user(async_session)

    response = await async_client.get(
        "/api/v1/locations/geocode", params={"q": "Navrangpura"}, headers=auth_header(citizen)
    )

    assert response.status_code == 200, response.text
    [place] = response.json()["data"]
    assert place["locality"] == "Navrangpura"
    assert place["latitude"] == pytest.approx(23.0365)


async def test_geocode_needs_a_signed_in_user(async_client, geocoder):
    response = await async_client.get("/api/v1/locations/geocode", params={"q": "Navrangpura"})

    assert response.status_code == 401
    assert geocoder.search_calls == 0


async def test_geocode_refuses_a_query_too_short_to_mean_anything(
    async_client, async_session, geocoder
):
    citizen = await make_async_user(async_session)

    response = await async_client.get(
        "/api/v1/locations/geocode", params={"q": " a "}, headers=auth_header(citizen)
    )

    assert response.status_code == 422
    assert geocoder.search_calls == 0


async def test_a_provider_failure_answers_503(async_client, async_session, geocoder):
    citizen = await make_async_user(async_session)
    geocoder.failures_left = 1

    response = await async_client.get(
        "/api/v1/locations/geocode", params={"q": "Navrangpura"}, headers=auth_header(citizen)
    )

    assert response.status_code == 503
    assert response.json()["message"] == geocoding_service.UNAVAILABLE_MESSAGE


async def test_reverse_geocode_answers_null_for_an_unknown_point(
    async_client, async_session, geocoder
):
    citizen = await make_async_user(async_session)
    geocoder.places = []

    response = await async_client.get(
        "/api/v1/locations/reverse-geocode",
        params={"latitude": 23.0, "longitude": 72.5},
        headers=auth_header(citizen),
    )

    assert response.status_code == 200
    assert response.json()["data"] is None


async def test_cache_keys_ignore_spacing_and_case():
    assert geocoding_service.build_search_cache_key(
        "nominatim", "Navrangpura,  Ahmedabad ", 5
    ) == geocoding_service.build_search_cache_key("nominatim", "navrangpura, ahmedabad", 5)
    assert geocoding_service.build_reverse_cache_key(
        "nominatim", 23.036501, 72.561102
    ) == geocoding_service.build_reverse_cache_key("nominatim", 23.0365012, 72.5611024)


async def test_calls_to_the_provider_are_spaced_by_its_interval(geocoder, monkeypatch):
    geocoder.min_interval_seconds = 0.3
    monkeypatch.setattr(geocoding_service, "_local_last_call_at", 0.0)

    started = time.monotonic()
    await geocoding_service.search_places("Navrangpura")
    await geocoding_service.search_places("Paldi")

    assert time.monotonic() - started >= 0.3
    assert geocoder.search_calls == 2


async def test_centroid_lookup_gives_none_when_the_provider_fails(geocoder):
    geocoder.failures_left = 1

    assert await geocoding_service.geocode_place("Navrangpura, Ahmedabad, India") is None


@needs_redis
async def test_the_same_address_costs_one_provider_call(redis_cache):
    geocoder = redis_cache

    first = await geocoding_service.search_places("Navrangpura, Ahmedabad")
    second = await geocoding_service.search_places("  navrangpura,   AHMEDABAD ")

    assert first == second == [NAVRANGPURA]
    assert geocoder.search_calls == 1


@needs_redis
async def test_a_failed_lookup_is_not_cached(redis_cache):
    geocoder = redis_cache
    geocoder.failures_left = 1

    with pytest.raises(ServiceUnavailableError):
        await geocoding_service.search_places("Paldi, Ahmedabad")
    places = await geocoding_service.search_places("Paldi, Ahmedabad")

    assert places == [NAVRANGPURA]
    assert geocoder.search_calls == 2

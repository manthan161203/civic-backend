"""Addresses to coordinates and back, cached and paced for the provider's limits.

Every result is cached for 30 days (in Redis when REDIS_URL is set), keyed on the normalised
query, so the same address costs one provider call. Calls to the provider are spaced at least
its ``min_interval_seconds`` apart across every API process: a Redis slot when Redis is there,
a per-process lock otherwise. A request that cannot get a slot in MAX_WAIT_SECONDS answers 503
instead of queueing without bound. Provider failures are never cached.
"""

import asyncio
import hashlib
import re
import time
from dataclasses import asdict
from typing import Optional

from app.core.exceptions import ServiceUnavailableError, ValidationError
from app.core.logger import get_logger
from app.integrations.cache import redis_client
from app.integrations.geocoding import get_geocoder
from app.integrations.geocoding.places import Geocoder, GeocodingUnavailableError, Place

logger = get_logger(__name__)

CACHE_TTL_SECONDS = 30 * 24 * 60 * 60
MIN_QUERY_CHARACTERS = 3
MAX_SEARCH_RESULTS = 5
# Five decimal places is about a metre: close enough to share a cached address.
REVERSE_COORDINATE_DECIMALS = 5
MAX_WAIT_SECONDS = 5.0
SLOT_POLL_SECONDS = 0.1
UNAVAILABLE_MESSAGE = "Address lookup is unavailable right now. Please try again shortly."

_local_lock = asyncio.Lock()
_local_last_call_at = 0.0


def normalise_query(query: str) -> str:
    """Lower case with single spaces, so "Navrangpura,  Ahmedabad" and "navrangpura, ahmedabad" share a cache entry."""
    return re.sub(r"\s+", " ", query).strip().lower()


def build_search_cache_key(backend: str, query: str, limit: int) -> str:
    digest = hashlib.sha256(normalise_query(query).encode()).hexdigest()
    return f"geocode:search:{backend}:{limit}:{digest}"


def build_reverse_cache_key(backend: str, latitude: float, longitude: float) -> str:
    places = REVERSE_COORDINATE_DECIMALS
    return f"geocode:reverse:{backend}:{latitude:.{places}f},{longitude:.{places}f}"


async def _wait_for_provider_slot(geocoder: Geocoder) -> None:
    """Returns once this process may call ``geocoder``; raises 503 after MAX_WAIT_SECONDS."""
    global _local_last_call_at
    if geocoder.min_interval_seconds <= 0:
        return
    hold_ms = int(geocoder.min_interval_seconds * 1000)
    deadline = time.monotonic() + MAX_WAIT_SECONDS
    while True:
        claimed = await redis_client.try_acquire_slot(f"geocoder:{geocoder.name}", hold_ms)
        if claimed is None:
            break
        if claimed:
            return
        if time.monotonic() >= deadline:
            raise ServiceUnavailableError(UNAVAILABLE_MESSAGE)
        await asyncio.sleep(SLOT_POLL_SECONDS)
    # Without Redis, space calls within this process.
    async with _local_lock:
        wait_seconds = _local_last_call_at + geocoder.min_interval_seconds - time.monotonic()
        if wait_seconds > MAX_WAIT_SECONDS:
            raise ServiceUnavailableError(UNAVAILABLE_MESSAGE)
        if wait_seconds > 0:
            await asyncio.sleep(wait_seconds)
        _local_last_call_at = time.monotonic()


async def search_places(query: str, limit: int = MAX_SEARCH_RESULTS) -> list[Place]:
    """Places matching ``query``, best first.

    Raises:
        ValidationError: 422, when the query is shorter than MIN_QUERY_CHARACTERS.
        ServiceUnavailableError: 503, when the provider fails or is busy.
    """
    if len(normalise_query(query)) < MIN_QUERY_CHARACTERS:
        raise ValidationError("q", f"must be at least {MIN_QUERY_CHARACTERS} characters")
    geocoder = get_geocoder()
    limit = max(1, min(limit, MAX_SEARCH_RESULTS))

    async def compute() -> list[dict]:
        await _wait_for_provider_slot(geocoder)
        return [asdict(place) for place in await geocoder.search(query.strip(), limit)]

    try:
        cached = await redis_client.get_or_compute(
            build_search_cache_key(geocoder.name, query, limit), CACHE_TTL_SECONDS, compute
        )
    except GeocodingUnavailableError as error:
        logger.warning("Geocoding search failed: %s", error)
        raise ServiceUnavailableError(UNAVAILABLE_MESSAGE) from error
    return [Place(**fields) for fields in cached]


async def reverse_geocode(latitude: float, longitude: float) -> Optional[Place]:
    """The address at a point, or None when the provider knows none.

    Raises:
        ServiceUnavailableError: 503, when the provider fails or is busy.
    """
    geocoder = get_geocoder()

    async def compute() -> Optional[dict]:
        await _wait_for_provider_slot(geocoder)
        place = await geocoder.reverse(latitude, longitude)
        return asdict(place) if place else None

    try:
        cached = await redis_client.get_or_compute(
            build_reverse_cache_key(geocoder.name, latitude, longitude), CACHE_TTL_SECONDS, compute
        )
    except GeocodingUnavailableError as error:
        logger.warning("Reverse geocoding failed: %s", error)
        raise ServiceUnavailableError(UNAVAILABLE_MESSAGE) from error
    return Place(**cached) if cached else None


async def geocode_place(place_query: str) -> Optional[Place]:
    """The best match for a district, taluka or ward name, for its centroid; None on any failure.

    A missing centroid only means the admin sets it by hand later, so nothing is raised.
    """
    try:
        places = await search_places(place_query, limit=1)
    except (ServiceUnavailableError, ValidationError) as error:
        logger.warning("Centroid geocoding failed: %s", error.message)
        return None
    if not places:
        logger.warning("Centroid geocoding found no match")
        return None
    return places[0]

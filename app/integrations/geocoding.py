"""Place-name geocoding through OpenStreetMap Nominatim.

Used to fill in a district, taluka or ward centroid when an admin creates one
without coordinates. A failure is never fatal: the location is saved without a
centroid and the admin can set it later.
"""

from dataclasses import dataclass
from typing import Optional

import httpx

from app.core.logger import get_logger

logger = get_logger(__name__)

NOMINATIM_SEARCH_URL = "https://nominatim.openstreetmap.org/search"
# Nominatim's usage policy requires an identifying User-Agent.
NOMINATIM_USER_AGENT = "CivicApp/1.0"
GEOCODING_TIMEOUT_SECONDS = 5.0


@dataclass(frozen=True)
class Coordinates:
    latitude: float
    longitude: float


async def geocode_place(place_query: str) -> Optional[Coordinates]:
    """The first Nominatim match for ``place_query``, or None when there is none or the call fails."""
    try:
        async with httpx.AsyncClient(timeout=GEOCODING_TIMEOUT_SECONDS) as http_client:
            response = await http_client.get(
                NOMINATIM_SEARCH_URL,
                params={"q": place_query, "format": "json", "limit": 1},
                headers={"User-Agent": NOMINATIM_USER_AGENT},
            )
            response.raise_for_status()
            matches = response.json()
    except (httpx.HTTPError, ValueError) as error:
        # A missing centroid silently breaks distance-based worker routing for
        # that ward, so the failure is logged even though it is not raised.
        logger.warning("Geocoding failed for %r: %s", place_query, error)
        return None
    if not matches:
        logger.warning("Geocoding found no match for %r", place_query)
        return None
    first_match = matches[0]
    return Coordinates(latitude=float(first_match["lat"]), longitude=float(first_match["lon"]))

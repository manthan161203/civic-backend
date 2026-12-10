"""Addresses and coordinates from OpenStreetMap Nominatim.

Nominatim's usage policy (operations.osmfoundation.org/policies/nominatim) allows at most one
request per second, requires an identifying User-Agent, forbids autocomplete, and asks that
results be cached. ``app/services/geocoding_service.py`` caches and paces every call; this
module only talks to the API. A failed call raises GeocodingUnavailableError, so a failure is
never cached as "no such place".
"""

from typing import Any, Optional

import httpx

from app.integrations.geocoding.places import GeocodingUnavailableError, Place
from app.integrations.http_tls import outbound_verify

NOMINATIM_BASE_URL = "https://nominatim.openstreetmap.org"
# Nominatim's usage policy requires an identifying User-Agent.
NOMINATIM_USER_AGENT = "CivicApp/1.0"
GEOCODING_TIMEOUT_SECONDS = 5.0
COUNTRY_CODES = "in"


class NominatimGeocoder:
    name = "nominatim"
    min_interval_seconds = 1.0

    async def search(self, query: str, limit: int) -> list[Place]:
        matches = await _get(
            "/search",
            {
                "q": query,
                "format": "jsonv2",
                "addressdetails": 1,
                "limit": limit,
                "countrycodes": COUNTRY_CODES,
            },
        )
        return [_to_place(match) for match in matches or []]

    async def reverse(self, latitude: float, longitude: float) -> Optional[Place]:
        match = await _get(
            "/reverse",
            {"lat": latitude, "lon": longitude, "format": "jsonv2", "addressdetails": 1},
        )
        if not match or "error" in match:
            return None
        return _to_place(match)


async def _get(path: str, params: dict[str, Any]) -> Any:
    try:
        async with httpx.AsyncClient(
            timeout=GEOCODING_TIMEOUT_SECONDS, verify=outbound_verify()
        ) as http_client:
            response = await http_client.get(
                NOMINATIM_BASE_URL + path,
                params=params,
                headers={"User-Agent": NOMINATIM_USER_AGENT},
            )
            response.raise_for_status()
            return response.json()
    except (httpx.HTTPError, ValueError) as error:
        raise GeocodingUnavailableError(
            f"Nominatim {path} failed: {type(error).__name__}"
        ) from error


def _to_place(match: dict[str, Any]) -> Place:
    address = match.get("address") or {}
    locality = (
        address.get("suburb")
        or address.get("neighbourhood")
        or address.get("city")
        or address.get("town")
        or address.get("village")
    )
    return Place(
        display_name=match.get("display_name", ""),
        latitude=float(match["lat"]),
        longitude=float(match["lon"]),
        street=address.get("road"),
        locality=locality,
        district=address.get("state_district") or address.get("county"),
        state=address.get("state"),
    )

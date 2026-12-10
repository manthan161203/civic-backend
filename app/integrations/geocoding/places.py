"""What every geocoding provider returns, and how it fails."""

from dataclasses import dataclass
from typing import Optional, Protocol


@dataclass(frozen=True)
class Place:
    display_name: str
    latitude: float
    longitude: float
    street: Optional[str] = None
    locality: Optional[str] = None
    district: Optional[str] = None
    state: Optional[str] = None


class GeocodingUnavailableError(Exception):
    """The provider could not answer; never cached, so the next call tries again."""


class Geocoder(Protocol):
    name: str
    #: The shortest gap between two calls to this provider, across every API process.
    min_interval_seconds: float

    async def search(self, query: str, limit: int) -> list[Place]: ...

    async def reverse(self, latitude: float, longitude: float) -> Optional[Place]: ...

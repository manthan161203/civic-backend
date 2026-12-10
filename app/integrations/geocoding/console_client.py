"""GEOCODING_BACKEND=console: finds nothing and logs the request, for working offline."""

from typing import Optional

from app.core.logger import get_logger
from app.integrations.geocoding.places import Place

logger = get_logger(__name__)


class ConsoleGeocoder:
    name = "console"
    min_interval_seconds = 0.0

    async def search(self, query: str, limit: int) -> list[Place]:
        logger.info("Console geocoder: search for %d place(s), returning none", limit)
        return []

    async def reverse(self, latitude: float, longitude: float) -> Optional[Place]:
        logger.info("Console geocoder: reverse lookup, returning none")
        return None

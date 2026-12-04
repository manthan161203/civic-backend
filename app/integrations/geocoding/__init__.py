"""Geocoding providers, chosen by GEOCODING_BACKEND."""

from app.core.config import settings
from app.integrations.geocoding.console_client import ConsoleGeocoder
from app.integrations.geocoding.nominatim_client import NominatimGeocoder
from app.integrations.geocoding.places import Geocoder


def get_geocoder() -> Geocoder:
    if settings.GEOCODING_BACKEND == "console":
        return ConsoleGeocoder()
    return NominatimGeocoder()

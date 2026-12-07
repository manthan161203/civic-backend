"""Distances and search boxes on the Earth's surface: the one implementation.

There were seven distance functions spread across routes and services (one using
the spherical law of cosines, which loses precision at short range) and four
bounding-box approximations, one of which divided by zero at the poles. They all
use these now.
"""

import math
from typing import NamedTuple

EARTH_RADIUS_KM = 6371.0
KM_PER_DEGREE_LATITUDE = 111.0
# Keeps the longitude span finite near the poles, where cos(latitude) reaches 0.
_MIN_COS_LATITUDE = 0.01


class BoundingBox(NamedTuple):
    min_latitude: float
    max_latitude: float
    min_longitude: float
    max_longitude: float


def haversine_km(
    latitude_a: float, longitude_a: float, latitude_b: float, longitude_b: float
) -> float:
    """Great-circle distance between two points, in kilometres."""
    phi_a, phi_b = math.radians(latitude_a), math.radians(latitude_b)
    delta_phi = math.radians(latitude_b - latitude_a)
    delta_lambda = math.radians(longitude_b - longitude_a)
    a = (
        math.sin(delta_phi / 2) ** 2
        + math.cos(phi_a) * math.cos(phi_b) * math.sin(delta_lambda / 2) ** 2
    )
    return EARTH_RADIUS_KM * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def haversine_meters(
    latitude_a: float, longitude_a: float, latitude_b: float, longitude_b: float
) -> float:
    """Great-circle distance between two points, in metres."""
    return haversine_km(latitude_a, longitude_a, latitude_b, longitude_b) * 1000


def bounding_box(latitude: float, longitude: float, radius_km: float) -> BoundingBox:
    """A latitude/longitude box that contains every point within ``radius_km``.

    Cheap to filter on in SQL. It over-includes the corners, so callers that need
    an exact radius check ``haversine_km`` on the rows the box returns.
    """
    latitude_delta = radius_km / KM_PER_DEGREE_LATITUDE
    cos_latitude = max(abs(math.cos(math.radians(latitude))), _MIN_COS_LATITUDE)
    longitude_delta = radius_km / (KM_PER_DEGREE_LATITUDE * cos_latitude)
    return BoundingBox(
        latitude - latitude_delta,
        latitude + latitude_delta,
        longitude - longitude_delta,
        longitude + longitude_delta,
    )


def is_circle_overlapping(
    latitude_a: float,
    longitude_a: float,
    radius_a_km: float,
    latitude_b: float,
    longitude_b: float,
    radius_b_km: float,
) -> bool:
    """Whether two circles overlap: their centres are closer than the sum of the radii."""
    return (
        haversine_km(latitude_a, longitude_a, latitude_b, longitude_b) < radius_a_km + radius_b_km
    )

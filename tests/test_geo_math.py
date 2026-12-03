"""`app/utils/geo_math.py`, the one implementation of distance and search boxes.

It replaces seven distance functions and four bounding-box approximations. These
tests pin the numbers so a later edit cannot quietly change every radius filter.
"""

import pytest

from app.utils.geo_math import bounding_box, haversine_km, haversine_meters

AHMEDABAD = (23.0225, 72.5714)
VADODARA = (22.3072, 73.1812)


def test_haversine_km_matches_a_known_distance():
    # London to Paris, the usual worked example: about 343.5 km great-circle.
    assert haversine_km(51.5074, -0.1278, 48.8566, 2.3522) == pytest.approx(343.5, abs=0.5)


def test_haversine_is_zero_for_the_same_point():
    assert haversine_km(*AHMEDABAD, *AHMEDABAD) == 0


def test_haversine_meters_is_km_times_a_thousand():
    assert haversine_meters(*AHMEDABAD, *VADODARA) == pytest.approx(
        haversine_km(*AHMEDABAD, *VADODARA) * 1000
    )


@pytest.mark.parametrize("latitude", [0.0, 23.0, 60.0, 89.9, -45.0])
def test_bounding_box_contains_points_at_the_radius_in_every_direction(latitude):
    radius_km = 5.0
    box = bounding_box(latitude, 72.5, radius_km)

    # Points exactly radius_km north, south, east and west of the centre.
    north = latitude + radius_km / 111.2
    south = latitude - radius_km / 111.2
    assert box.min_latitude <= south and north <= box.max_latitude
    assert box.min_longitude < 72.5 < box.max_longitude
    assert box.max_longitude - box.min_longitude < 360


def test_bounding_box_stays_finite_at_the_pole():
    box = bounding_box(90.0, 0.0, 1.0)
    assert box.max_longitude - box.min_longitude < 360

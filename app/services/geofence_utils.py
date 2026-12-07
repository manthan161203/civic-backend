"""The geofence size limit and the overlap test."""

from app.utils.geo_math import haversine_km

# The one geofence size limit: the schemas and the broadcast check read it.
MAX_GEOFENCE_RADIUS_KM = 50.0


def check_geofences_intersect(
    lat1: float, lon1: float, radius1_km: float, lat2: float, lon2: float, radius2_km: float
) -> bool:
    """Whether two circles overlap: their centres are closer than the sum of the radii."""
    return haversine_km(lat1, lon1, lat2, lon2) < (radius1_km + radius2_km)

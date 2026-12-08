"""Geographic limits shared by schemas and services."""

# The one geofence size limit: the schemas and the broadcast check read it.
MAX_GEOFENCE_RADIUS_KM = 50.0

# How far from a report's pin a ward's centre may be for the report to be filed in it, and the
# default radius of GET /locations/nearby-ward (the mobile app asks with the same 10 km).
NEAREST_WARD_RADIUS_KM = 10.0

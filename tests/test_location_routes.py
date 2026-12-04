"""/api/v1/locations and the legacy /locations adapters over the same service."""

import uuid

import pytest
import pytest_asyncio

from app.constants.enums import UserRole
from app.integrations.geocoding.nominatim_client import Coordinates
from app.models.location_model import District, Taluka, Ward
from app.services import location_service
from tests.conftest import auth_header
from tests.support.async_db import make_async_user

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio


@pytest.fixture
def geocoder(monkeypatch):
    """Replaces Nominatim; records each query and answers with ``result``."""

    class FakeGeocoder:
        result: Coordinates | None = Coordinates(latitude=22.3, longitude=70.8)
        queries: list[str] = []

        async def __call__(self, place_query: str) -> Coordinates | None:
            self.queries.append(place_query)
            return self.result

    fake = FakeGeocoder()
    fake.queries = []
    monkeypatch.setattr(location_service, "geocode_place", fake)
    return fake


@pytest_asyncio.fixture
async def locations(async_session):
    """Two districts; Rajkot has two talukas, and Rajkot taluka has two wards."""
    rajkot = District(id=uuid.uuid4(), name="Rajkot", state_name="Gujarat")
    surat = District(id=uuid.uuid4(), name="Surat", state_name="Gujarat")
    rajkot_taluka = Taluka(id=uuid.uuid4(), name="Rajkot", district_id=rajkot.id)
    gondal = Taluka(id=uuid.uuid4(), name="Gondal", district_id=rajkot.id)
    ward_two = Ward(
        id=uuid.uuid4(),
        name="Raiya",
        ward_number=2,
        taluka_id=rajkot_taluka.id,
        centroid_lat=22.30,
        centroid_lon=70.78,
    )
    ward_one = Ward(
        id=uuid.uuid4(),
        name="Kalavad Road",
        ward_number=1,
        taluka_id=rajkot_taluka.id,
        centroid_lat=22.29,
        centroid_lon=70.77,
    )
    async_session.add_all([rajkot, surat])
    await async_session.flush()
    async_session.add_all([rajkot_taluka, gondal])
    await async_session.flush()
    async_session.add_all([ward_two, ward_one])
    await async_session.flush()
    return {
        "rajkot": rajkot,
        "surat": surat,
        "rajkot_taluka": rajkot_taluka,
        "gondal": gondal,
        "ward_one": ward_one,
        "ward_two": ward_two,
    }


# ── Reads ─────────────────────────────────────────────────────────────────────


async def test_location_tree_returns_sorted_hierarchy_in_envelope(async_client, locations):
    response = await async_client.get("/api/v1/locations/tree")

    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    rajkot = next(district for district in body["data"] if district["name"] == "Rajkot")
    assert [taluka["name"] for taluka in rajkot["talukas"]] == ["Gondal", "Rajkot"]
    rajkot_taluka = rajkot["talukas"][1]
    assert [ward["ward_number"] for ward in rajkot_taluka["wards"]] == [1, 2]
    assert rajkot_taluka["wards"][0]["geocoded"] is True


async def test_list_talukas_returns_404_envelope_for_unknown_district(async_client):
    response = await async_client.get(f"/api/v1/locations/districts/{uuid.uuid4()}/talukas")

    assert response.status_code == 404
    assert response.json()["success"] is False


async def test_suggest_puts_prefix_matches_first_and_scopes_to_district(async_client, locations):
    response = await async_client.get(
        "/api/v1/locations/suggest",
        params={"q": "ra", "district_id": str(locations["rajkot"].id)},
    )

    names = [suggestion["name"] for suggestion in response.json()["data"]]
    assert names[:3] == ["Raiya", "Rajkot", "Rajkot"]
    assert "Kalavad Road" not in names

    wards_only = await async_client.get(
        "/api/v1/locations/suggest", params={"q": "road", "level": "ward"}
    )
    assert [suggestion["path"] for suggestion in wards_only.json()["data"]] == [
        "Rajkot / Rajkot / Kalavad Road"
    ]


async def test_nearby_ward_returns_nearest_within_radius_and_null_outside(async_client, locations):
    near = await async_client.get(
        "/api/v1/locations/nearby-ward", params={"latitude": 22.301, "longitude": 70.781}
    )
    far = await async_client.get(
        "/api/v1/locations/nearby-ward", params={"latitude": 23.5, "longitude": 72.5}
    )

    assert near.json()["data"]["name"] == "Raiya"
    assert near.json()["data"]["distance_km"] < 1
    assert far.status_code == 200
    assert far.json()["data"] is None


# ── Writes and scope ──────────────────────────────────────────────────────────


async def test_create_district_geocodes_when_no_centroid_given(
    async_client, async_session, geocoder
):
    admin = await make_async_user(async_session, UserRole.ADMIN)

    response = await async_client.post(
        "/api/v1/locations/districts", json={"name": "Amreli"}, headers=auth_header(admin)
    )

    assert response.status_code == 201
    assert response.json()["data"]["centroid_lat"] == 22.3
    assert geocoder.queries == ["Amreli, Gujarat, India"]


async def test_create_district_returns_409_for_duplicate_name(
    async_client, async_session, locations, geocoder
):
    admin = await make_async_user(async_session, UserRole.ADMIN)

    response = await async_client.post(
        "/api/v1/locations/districts", json={"name": "Rajkot"}, headers=auth_header(admin)
    )

    assert response.status_code == 409


async def test_create_district_returns_403_for_district_admin(
    async_client, async_session, locations
):
    district_admin = await make_async_user(
        async_session, UserRole.DISTRICT_ADMIN, district_id=locations["rajkot"].id
    )

    response = await async_client.post(
        "/api/v1/locations/districts", json={"name": "Amreli"}, headers=auth_header(district_admin)
    )

    assert response.status_code == 403
    assert response.json()["success"] is False


async def test_create_taluka_returns_403_for_admin_of_another_district(
    async_client, async_session, locations, geocoder
):
    surat_admin = await make_async_user(
        async_session, UserRole.DISTRICT_ADMIN, district_id=locations["surat"].id
    )

    response = await async_client.post(
        f"/api/v1/locations/districts/{locations['rajkot'].id}/talukas",
        json={"name": "Jasdan"},
        headers=auth_header(surat_admin),
    )

    assert response.status_code == 403
    assert geocoder.queries == []


async def test_update_ward_returns_403_for_admin_of_another_taluka(
    async_client, async_session, locations
):
    gondal_admin = await make_async_user(
        async_session, UserRole.TALUKA_ADMIN, taluka_id=locations["gondal"].id
    )

    response = await async_client.patch(
        f"/api/v1/locations/wards/{locations['ward_one'].id}",
        json={"name": "Renamed"},
        headers=auth_header(gondal_admin),
    )

    assert response.status_code == 403


async def test_update_ward_returns_409_for_taken_ward_number(
    async_client, async_session, locations
):
    taluka_admin = await make_async_user(
        async_session, UserRole.TALUKA_ADMIN, taluka_id=locations["rajkot_taluka"].id
    )

    response = await async_client.patch(
        f"/api/v1/locations/wards/{locations['ward_one'].id}",
        json={"ward_number": 2},
        headers=auth_header(taluka_admin),
    )

    assert response.status_code == 409


async def test_update_ward_changes_only_the_fields_sent(async_client, async_session, locations):
    taluka_admin = await make_async_user(
        async_session, UserRole.TALUKA_ADMIN, taluka_id=locations["rajkot_taluka"].id
    )

    response = await async_client.patch(
        f"/api/v1/locations/wards/{locations['ward_one'].id}",
        json={"name": "Kalavad"},
        headers=auth_header(taluka_admin),
    )

    ward = response.json()["data"]
    assert response.status_code == 200
    assert (ward["name"], ward["ward_number"], ward["centroid_lat"]) == ("Kalavad", 1, 22.29)


async def test_delete_district_removes_its_talukas_and_wards(
    async_client, async_session, locations
):
    admin = await make_async_user(async_session, UserRole.ADMIN)

    response = await async_client.delete(
        f"/api/v1/locations/districts/{locations['rajkot'].id}", headers=auth_header(admin)
    )

    assert response.status_code == 200
    assert await async_session.get(Ward, locations["ward_one"].id, populate_existing=True) is None


async def test_geocode_ward_returns_422_when_no_match(
    async_client, async_session, locations, geocoder
):
    geocoder.result = None
    admin = await make_async_user(async_session, UserRole.ADMIN)

    response = await async_client.post(
        f"/api/v1/locations/wards/{locations['ward_one'].id}/geocode", headers=auth_header(admin)
    )

    assert response.status_code == 422
    assert geocoder.queries == ["Kalavad Road, Rajkot, Rajkot, India"]


async def test_location_writes_return_401_without_token(async_client):
    response = await async_client.post("/api/v1/locations/districts", json={"name": "Amreli"})

    assert response.status_code == 401


# ── Legacy adapters ───────────────────────────────────────────────────────────


async def test_legacy_tree_returns_bare_list(async_client, locations):
    response = await async_client.get("/locations/tree")

    assert response.status_code == 200
    assert isinstance(response.json(), list)
    assert {"id", "name", "state_name", "geocoded", "talukas"} <= set(response.json()[0])


async def test_legacy_ward_update_takes_query_parameters(async_client, async_session, locations):
    admin = await make_async_user(async_session, UserRole.ADMIN)

    response = await async_client.patch(
        f"/locations/wards/{locations['ward_two'].id}",
        params={"name": "Raiya Road"},
        headers=auth_header(admin),
    )

    assert response.status_code == 200
    assert response.json()["name"] == "Raiya Road"
    assert response.json()["ward_number"] == 2


async def test_legacy_delete_returns_204_and_legacy_errors_use_detail(
    async_client, async_session, locations
):
    admin = await make_async_user(async_session, UserRole.ADMIN)

    deleted = await async_client.delete(
        f"/locations/wards/{locations['ward_two'].id}", headers=auth_header(admin)
    )
    missing = await async_client.delete(
        f"/locations/wards/{locations['ward_two'].id}", headers=auth_header(admin)
    )

    assert deleted.status_code == 204
    assert missing.status_code == 404
    assert "detail" in missing.json()


async def test_legacy_suggest_returns_nothing_for_unknown_type(async_client, locations):
    response = await async_client.get("/locations/suggest", params={"q": "ra", "type": "state"})

    assert response.json() == []


async def test_district_created_twice_at_once_answers_409_not_a_duplicate(
    async_client, async_session, monkeypatch
):
    """The "already exists?" check and the insert raced; without a unique key both inserted."""
    from unittest.mock import AsyncMock

    from app.repositories.location_repository import DistrictRepository

    admin = await make_async_user(async_session, UserRole.ADMIN)
    body = {
        "name": "Race District",
        "state_name": "Gujarat",
        "centroid_lat": 22.3,
        "centroid_lon": 70.8,
    }
    first = await async_client.post(
        "/api/v1/locations/districts", headers=auth_header(admin), json=body
    )
    monkeypatch.setattr(DistrictRepository, "find_by_name", AsyncMock(return_value=None))

    second = await async_client.post(
        "/api/v1/locations/districts", headers=auth_header(admin), json=body
    )

    assert first.status_code == 201, first.text
    assert second.status_code == 409, second.text

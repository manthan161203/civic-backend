"""Geofences and geofence broadcasts, on /api/v1/admin and the legacy paths.

Ported from the sync tests in test_geofence_scope.py and test_geofence_activity.py: zones
belong to a place and read as 404 outside the admin's area, a scoped admin cannot choose
the place, the overlap check sees only the admin's zones, workers in a zone carry the age
of their fix, and every broadcast is recorded.

Before this:
- an ad-hoc broadcast circle reached people outside the admin's area;
- moving or resizing a zone skipped the overlap check;
- a scoped admin with no area assigned created a state-level zone they could not see;
- the broadcast title and body were unbounded query parameters.
"""

import uuid
from datetime import timedelta

import pytest
import pytest_asyncio
from sqlalchemy import func, select

from app.constants.enums import UserRole
from app.constants.outbox import OutboxKind
from app.core.time import now_utc
from app.models.geofence_alert_model import GeofenceAlert
from app.models.geofence_model import Geofence
from app.models.notification_model import Notification
from app.models.outbox_message_model import OutboxMessage
from tests.conftest import auth_header
from tests.support.async_db import make_async_user

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio

ZONES = "/api/v1/admin/geofences"
ALERTS = "/api/v1/admin/geofence-alerts"
# The zone most tests use: 2 km around a point in Ahmedabad.
ZONE_LAT, ZONE_LNG, ZONE_RADIUS = 23.0225, 72.5714, 2.0


@pytest_asyncio.fixture
async def people(async_session, async_hierarchy):
    place = async_hierarchy
    return dict(
        place=place,
        ward_admin=await make_async_user(
            async_session, UserRole.WARD_ADMIN, ward_id=place["ward"].id
        ),
        other_ward_admin=await make_async_user(
            async_session, UserRole.WARD_ADMIN, ward_id=place["other_ward"].id
        ),
        taluka_admin=await make_async_user(
            async_session, UserRole.TALUKA_ADMIN, taluka_id=place["taluka"].id
        ),
        super_admin=await make_async_user(async_session, UserRole.ADMIN, name="Super"),
    )


async def _zone(async_session, creator, place=None, ward_key="ward", **fields):
    """A zone with its full ward, taluka and district chain; ``place=None`` is state-level."""
    defaults = dict(
        id=uuid.uuid4(),
        name="Depot",
        latitude=ZONE_LAT,
        longitude=ZONE_LNG,
        radius_km=ZONE_RADIUS,
        created_by_id=creator.id,
    )
    if place is not None:
        taluka = place["taluka" if ward_key == "ward" else "other_taluka"]
        defaults.update(
            ward_id=place[ward_key].id, taluka_id=taluka.id, district_id=taluka.district_id
        )
    defaults.update(fields)
    zone = Geofence(**defaults)
    async_session.add(zone)
    await async_session.flush()
    return zone


async def _worker_at(async_session, place, lat, lng, *, minutes_ago=1, ward_key="ward", **fields):
    return await make_async_user(
        async_session,
        UserRole.WORKER,
        latitude=lat,
        longitude=lng,
        location_updated_at=now_utc() - timedelta(minutes=minutes_ago),
        ward_id=place[ward_key].id,
        **fields,
    )


async def _list_ids(async_client, user):
    response = await async_client.get(ZONES, headers=auth_header(user))
    assert response.status_code == 200, response.text
    return {item["id"] for item in response.json()["data"]["items"]}


async def _workers_in(async_client, user, zone):
    response = await async_client.get(f"{ZONES}/{zone.id}/workers", headers=auth_header(user))
    assert response.status_code == 200, response.text
    return response.json()["data"]


async def _count(async_session, model, *conditions):
    return await async_session.scalar(select(func.count()).select_from(model).where(*conditions))


# ── Who sees which zone ───────────────────────────────────────────────────────


async def test_ward_admin_sees_only_their_own_wards_zones(async_client, async_session, people):
    mine = await _zone(async_session, people["ward_admin"], people["place"])
    theirs = await _zone(
        async_session, people["other_ward_admin"], people["place"], ward_key="other_ward"
    )

    visible = await _list_ids(async_client, people["ward_admin"])

    assert str(mine.id) in visible
    assert str(theirs.id) not in visible


async def test_taluka_admin_sees_a_ward_zone_beneath_them(async_client, async_session, people):
    zone = await _zone(async_session, people["ward_admin"], people["place"])

    assert str(zone.id) in await _list_ids(async_client, people["taluka_admin"])


async def test_state_level_zones_are_listed_for_the_super_admin_only(
    async_client, async_session, people
):
    scoped = await _zone(async_session, people["ward_admin"], people["place"])
    state_level = await _zone(async_session, people["super_admin"], name="Statewide")

    assert {str(scoped.id), str(state_level.id)} <= await _list_ids(
        async_client, people["super_admin"]
    )
    assert str(state_level.id) not in await _list_ids(async_client, people["ward_admin"])


async def test_zone_list_total_counts_only_the_admins_area(async_client, async_session, people):
    await _zone(async_session, people["ward_admin"], people["place"])
    for _ in range(2):
        await _zone(
            async_session, people["other_ward_admin"], people["place"], ward_key="other_ward"
        )

    response = await async_client.get(ZONES, headers=auth_header(people["ward_admin"]))

    assert response.json()["data"]["total"] == 1


async def test_zone_list_is_empty_for_a_ward_admin_without_a_ward(
    async_client, async_session, people
):
    stranded = await make_async_user(async_session, UserRole.WARD_ADMIN, ward_id=None)
    await _zone(async_session, people["super_admin"], name="Statewide")

    assert await _list_ids(async_client, stranded) == set()


# ── Changing zones outside the area ───────────────────────────────────────────


async def test_zone_delete_returns_404_for_another_wards_zone(async_client, async_session, people):
    theirs = await _zone(
        async_session, people["other_ward_admin"], people["place"], ward_key="other_ward"
    )

    response = await async_client.delete(
        f"{ZONES}/{theirs.id}", headers=auth_header(people["ward_admin"])
    )

    assert response.status_code == 404, response.text
    assert await _count(async_session, Geofence, Geofence.id == theirs.id) == 1


async def test_zone_edit_returns_404_for_another_wards_zone(async_client, async_session, people):
    theirs = await _zone(
        async_session,
        people["other_ward_admin"],
        people["place"],
        ward_key="other_ward",
        name="Theirs",
    )

    response = await async_client.patch(
        f"{ZONES}/{theirs.id}",
        headers=auth_header(people["ward_admin"]),
        json={"name": "Hijacked"},
    )

    assert response.status_code == 404, response.text
    assert await async_session.scalar(select(Geofence.name).where(Geofence.id == theirs.id)) == (
        "Theirs"
    )


async def test_zone_outside_the_area_reads_the_same_as_a_missing_one(
    async_client, async_session, people
):
    theirs = await _zone(
        async_session, people["other_ward_admin"], people["place"], ward_key="other_ward"
    )
    missing_id = uuid.uuid4()
    headers = auth_header(people["ward_admin"])

    real = await async_client.delete(f"{ZONES}/{theirs.id}", headers=headers)
    absent = await async_client.delete(f"{ZONES}/{missing_id}", headers=headers)

    assert real.status_code == absent.status_code == 404
    assert real.json()["message"].replace(str(theirs.id), "ID") == absent.json()["message"].replace(
        str(missing_id), "ID"
    )


async def test_ward_admin_cannot_delete_a_state_level_zone(async_client, async_session, people):
    state_level = await _zone(async_session, people["super_admin"])

    response = await async_client.delete(
        f"{ZONES}/{state_level.id}", headers=auth_header(people["ward_admin"])
    )

    assert response.status_code == 404


async def test_ward_admin_renames_and_deletes_their_own_zone(async_client, async_session, people):
    mine = await _zone(async_session, people["ward_admin"], people["place"])
    headers = auth_header(people["ward_admin"])

    renamed = await async_client.patch(
        f"{ZONES}/{mine.id}", headers=headers, json={"name": "  Renamed  "}
    )
    deleted = await async_client.delete(f"{ZONES}/{mine.id}", headers=headers)

    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["data"]["name"] == "Renamed"
    assert deleted.status_code == 204, deleted.text


async def test_zone_edit_returns_400_with_no_fields(async_client, async_session, people):
    mine = await _zone(async_session, people["ward_admin"], people["place"])

    response = await async_client.patch(
        f"{ZONES}/{mine.id}", headers=auth_header(people["ward_admin"]), json={}
    )

    assert response.status_code == 400, response.text


# ── Creating zones ────────────────────────────────────────────────────────────


def _new_zone(name="New zone", latitude=21.1, longitude=70.1, radius_km=1.0, **fields):
    return dict(name=name, latitude=latitude, longitude=longitude, radius_km=radius_km, **fields)


async def test_zone_create_stamps_the_creators_full_place_chain(async_client, people):
    response = await async_client.post(
        ZONES, headers=auth_header(people["ward_admin"]), json=_new_zone()
    )

    assert response.status_code == 201, response.text
    created = response.json()["data"]
    assert created["ward_id"] == str(people["place"]["ward"].id)
    assert created["taluka_id"] == str(people["place"]["taluka"].id)
    assert created["district_id"] == str(people["place"]["district"].id)
    assert created["created_by_name"] == people["ward_admin"].name


async def test_zone_create_ignores_a_place_a_scoped_admin_asks_for(async_client, people):
    response = await async_client.post(
        ZONES,
        headers=auth_header(people["ward_admin"]),
        json=_new_zone(ward_id=str(people["place"]["other_ward"].id)),
    )

    assert response.status_code == 201, response.text
    assert response.json()["data"]["ward_id"] == str(people["place"]["ward"].id)


async def test_zone_create_returns_403_for_a_ward_admin_without_a_ward(async_client, async_session):
    stranded = await make_async_user(async_session, UserRole.WARD_ADMIN, ward_id=None)

    response = await async_client.post(ZONES, headers=auth_header(stranded), json=_new_zone())

    assert response.status_code == 403, response.text
    assert await _count(async_session, Geofence, Geofence.created_by_id == stranded.id) == 0


async def test_super_admin_targets_a_ward_and_gets_its_full_chain(async_client, people):
    response = await async_client.post(
        ZONES,
        headers=auth_header(people["super_admin"]),
        json=_new_zone(ward_id=str(people["place"]["ward"].id)),
    )

    assert response.status_code == 201, response.text
    created = response.json()["data"]
    assert created["taluka_id"] == str(people["place"]["taluka"].id)
    assert created["district_id"] == str(people["place"]["district"].id)


async def test_super_admin_without_a_target_creates_a_state_level_zone(async_client, people):
    response = await async_client.post(
        ZONES, headers=auth_header(people["super_admin"]), json=_new_zone()
    )

    assert response.status_code == 201, response.text
    created = response.json()["data"]
    assert (created["ward_id"], created["taluka_id"], created["district_id"]) == (None, None, None)


async def test_zone_create_returns_404_for_a_missing_ward(async_client, people):
    response = await async_client.post(
        ZONES,
        headers=auth_header(people["super_admin"]),
        json=_new_zone(ward_id=str(uuid.uuid4())),
    )

    assert response.status_code == 404, response.text


@pytest.mark.parametrize("radius_km", [0.05, 50.5])
async def test_zone_create_returns_422_for_a_radius_out_of_bounds(async_client, people, radius_km):
    response = await async_client.post(
        ZONES, headers=auth_header(people["super_admin"]), json=_new_zone(radius_km=radius_km)
    )

    assert response.status_code == 422, response.text


# ── Overlaps ──────────────────────────────────────────────────────────────────


async def test_zone_create_overlap_check_does_not_name_zones_outside_the_area(
    async_client, async_session, people
):
    await _zone(
        async_session,
        people["other_ward_admin"],
        people["place"],
        ward_key="other_ward",
        name="Secret Zone",
        latitude=25.0,
        longitude=75.0,
        radius_km=5.0,
    )

    response = await async_client.post(
        ZONES,
        headers=auth_header(people["ward_admin"]),
        json=_new_zone(latitude=25.0, longitude=75.0, radius_km=5.0),
    )

    assert response.status_code == 201, response.text
    assert "Secret Zone" not in response.text


async def test_zone_create_returns_409_for_an_overlap_in_the_area(
    async_client, async_session, people
):
    await _zone(
        async_session,
        people["ward_admin"],
        people["place"],
        name="Existing",
        latitude=25.0,
        longitude=75.0,
        radius_km=5.0,
    )

    response = await async_client.post(
        ZONES,
        headers=auth_header(people["ward_admin"]),
        json=_new_zone(latitude=25.0, longitude=75.0, radius_km=5.0),
    )

    assert response.status_code == 409, response.text
    assert "Existing" in response.text


async def test_zone_move_returns_409_when_it_lands_on_another_zone(
    async_client, async_session, people
):
    await _zone(async_session, people["ward_admin"], people["place"], name="Fixed", latitude=23.0)
    moving = await _zone(
        async_session, people["ward_admin"], people["place"], name="Moving", latitude=23.5
    )

    response = await async_client.patch(
        f"{ZONES}/{moving.id}",
        headers=auth_header(people["ward_admin"]),
        json={"latitude": 23.0},
    )

    assert response.status_code == 409, response.text
    assert "Fixed" in response.text
    assert await async_session.scalar(
        select(Geofence.latitude)
        .where(Geofence.id == moving.id)
        .execution_options(populate_existing=True)
    ) == pytest.approx(23.5)


async def test_zone_resize_returns_409_when_it_grows_into_another_zone(
    async_client, async_session, people
):
    await _zone(async_session, people["ward_admin"], people["place"], name="Near", latitude=23.0)
    growing = await _zone(
        async_session, people["ward_admin"], people["place"], name="Growing", latitude=23.1
    )

    response = await async_client.patch(
        f"{ZONES}/{growing.id}",
        headers=auth_header(people["ward_admin"]),
        json={"radius_km": 20.0},
    )

    assert response.status_code == 409, response.text


async def test_zone_small_move_does_not_conflict_with_itself(async_client, async_session, people):
    zone = await _zone(async_session, people["ward_admin"], people["place"])

    response = await async_client.patch(
        f"{ZONES}/{zone.id}",
        headers=auth_header(people["ward_admin"]),
        json={"latitude": ZONE_LAT + 0.001, "radius_km": 3.0},
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"]["radius_km"] == 3.0


# ── Workers in a zone ─────────────────────────────────────────────────────────


async def test_zone_workers_lists_only_active_workers_inside_the_radius(
    async_client, async_session, people
):
    place, admin = people["place"], people["super_admin"]
    zone = await _zone(async_session, admin, place)
    inside = await _worker_at(async_session, place, ZONE_LAT + 0.005, ZONE_LNG, name="Inside")
    await _worker_at(async_session, place, ZONE_LAT + 0.5, ZONE_LNG + 0.5, name="Far away")
    await _worker_at(async_session, place, ZONE_LAT, ZONE_LNG, name="Off", is_active=False)
    await make_async_user(async_session, UserRole.WORKER, ward_id=place["ward"].id)
    await make_async_user(async_session, UserRole.CITIZEN, latitude=ZONE_LAT, longitude=ZONE_LNG)

    listed = await _workers_in(async_client, admin, zone)

    assert [worker["id"] for worker in listed["workers"]] == [str(inside.id)]
    assert listed["total"] == 1
    assert listed["geofence"]["id"] == str(zone.id)


async def test_zone_workers_are_sorted_nearest_first(async_client, async_session, people):
    place, admin = people["place"], people["super_admin"]
    zone = await _zone(async_session, admin, place)
    await _worker_at(async_session, place, ZONE_LAT + 0.010, ZONE_LNG, name="Further")
    await _worker_at(async_session, place, ZONE_LAT + 0.001, ZONE_LNG, name="Nearer")

    listed = await _workers_in(async_client, admin, zone)

    assert [worker["name"] for worker in listed["workers"]] == ["Nearer", "Further"]


async def test_zone_workers_flags_an_old_or_missing_fix_as_stale(
    async_client, async_session, people
):
    place, admin = people["place"], people["super_admin"]
    zone = await _zone(async_session, admin, place)
    await _worker_at(async_session, place, ZONE_LAT, ZONE_LNG, name="Old", minutes_ago=180)
    await _worker_at(async_session, place, ZONE_LAT + 0.001, ZONE_LNG, name="Fresh", minutes_ago=2)
    await make_async_user(
        async_session,
        UserRole.WORKER,
        name="Unknown",
        latitude=ZONE_LAT + 0.002,
        longitude=ZONE_LNG,
        location_updated_at=None,
        ward_id=place["ward"].id,
    )

    listed = await _workers_in(async_client, admin, zone)

    by_name = {worker["name"]: worker for worker in listed["workers"]}
    assert by_name["Old"]["is_stale"] is True
    assert by_name["Old"]["location_age_minutes"] > 170
    assert by_name["Fresh"]["is_stale"] is False
    assert by_name["Unknown"]["is_stale"] is True
    assert by_name["Unknown"]["location_age_minutes"] is None
    assert (listed["total"], listed["fresh"]) == (3, 1)


async def test_zone_workers_returns_404_for_a_zone_outside_the_area(
    async_client, async_session, people
):
    zone = await _zone(async_session, people["super_admin"], people["place"])

    response = await async_client.get(
        f"{ZONES}/{zone.id}/workers", headers=auth_header(people["other_ward_admin"])
    )

    assert response.status_code == 404


async def test_zone_workers_leaves_out_workers_outside_the_admins_area(
    async_client, async_session, people
):
    place = people["place"]
    zone = await _zone(async_session, people["super_admin"], place)
    await _worker_at(async_session, place, ZONE_LAT, ZONE_LNG, name="Mine")
    await _worker_at(async_session, place, ZONE_LAT, ZONE_LNG, name="Other", ward_key="other_ward")

    listed = await _workers_in(async_client, people["ward_admin"], zone)

    assert [worker["name"] for worker in listed["workers"]] == ["Mine"]


# ── Broadcasts ────────────────────────────────────────────────────────────────


async def _resident(async_session, place, ward_key="ward", **fields):
    defaults = dict(
        latitude=ZONE_LAT,
        longitude=ZONE_LNG,
        fcm_token=f"token-{uuid.uuid4()}",
        ward_id=place[ward_key].id,
    )
    defaults.update(fields)
    return await make_async_user(async_session, UserRole.CITIZEN, **defaults)


async def test_zone_broadcast_queues_a_notification_and_push_and_links_the_alert(
    async_client, async_session, people
):
    place, admin = people["place"], people["super_admin"]
    zone = await _zone(async_session, admin, place)
    resident = await _resident(async_session, place)
    pushes_before = await _count(
        async_session, OutboxMessage, OutboxMessage.kind == OutboxKind.PUSH
    )

    response = await async_client.post(
        ALERTS,
        headers=auth_header(admin),
        json={"geofence_id": str(zone.id), "title": "Flood warning", "body": "Avoid the area"},
    )

    assert response.status_code == 201, response.text
    alert = response.json()["data"]
    assert (alert["geofence_id"], alert["recipients_notified"]) == (str(zone.id), 1)
    assert alert["sent_by_name"] == "Super"
    assert await _count(async_session, Notification, Notification.user_id == resident.id) == 1
    pushes_after = await _count(async_session, OutboxMessage, OutboxMessage.kind == OutboxKind.PUSH)
    assert pushes_after == pushes_before + 1
    history = await async_client.get(f"{ZONES}/{zone.id}/alerts", headers=auth_header(admin))
    assert [item["title"] for item in history.json()["data"]["items"]] == ["Flood warning"]


async def test_adhoc_broadcast_is_recorded_without_a_zone(async_client, async_session, people):
    admin = people["super_admin"]
    zone = await _zone(async_session, admin, people["place"])

    response = await async_client.post(
        ALERTS,
        headers=auth_header(admin),
        json={
            "latitude": ZONE_LAT,
            "longitude": ZONE_LNG,
            "radius_km": ZONE_RADIUS,
            "title": "One-off",
            "body": "Ad-hoc circle",
        },
    )

    assert response.status_code == 201, response.text
    assert response.json()["data"]["geofence_id"] is None
    history = await async_client.get(f"{ZONES}/{zone.id}/alerts", headers=auth_header(admin))
    assert history.json()["data"]["total"] == 0


async def test_adhoc_broadcast_skips_people_outside_the_admins_area(
    async_client, async_session, people
):
    place = people["place"]
    mine = await _resident(async_session, place)
    outsider = await _resident(async_session, place, ward_key="other_ward")

    response = await async_client.post(
        ALERTS,
        headers=auth_header(people["ward_admin"]),
        json={
            "latitude": ZONE_LAT,
            "longitude": ZONE_LNG,
            "radius_km": 1.0,
            "title": "Water cut",
            "body": "Supply off",
        },
    )

    assert response.status_code == 201, response.text
    assert response.json()["data"]["recipients_notified"] == 1
    assert await _count(async_session, Notification, Notification.user_id == mine.id) == 1
    assert await _count(async_session, Notification, Notification.user_id == outsider.id) == 0


async def test_broadcast_skips_people_outside_the_circle_or_without_a_device(
    async_client, async_session, people
):
    place, admin = people["place"], people["super_admin"]
    await _resident(async_session, place, latitude=ZONE_LAT + 0.5)
    await _resident(async_session, place, fcm_token=None)
    await _resident(async_session, place, is_active=False)

    response = await async_client.post(
        ALERTS,
        headers=auth_header(admin),
        json={
            "latitude": ZONE_LAT,
            "longitude": ZONE_LNG,
            "radius_km": 1.0,
            "title": "Nobody",
            "body": "x",
        },
    )

    assert response.json()["data"]["recipients_notified"] == 0


async def test_deleting_a_zone_keeps_its_broadcasts(async_client, async_session, people):
    admin = people["super_admin"]
    zone = await _zone(async_session, admin, people["place"])
    await async_client.post(
        ALERTS,
        headers=auth_header(admin),
        json={"geofence_id": str(zone.id), "title": "Historic", "body": "x"},
    )

    deleted = await async_client.delete(f"{ZONES}/{zone.id}", headers=auth_header(admin))

    assert deleted.status_code == 204, deleted.text
    kept = await async_session.scalar(
        select(GeofenceAlert)
        .where(GeofenceAlert.title == "Historic")
        .execution_options(populate_existing=True)
    )
    assert kept is not None and kept.geofence_id is None


@pytest.mark.parametrize(
    "aim",
    [
        {"geofence_id": str(uuid.uuid4()), "latitude": 23.0, "longitude": 72.0, "radius_km": 1.0},
        {},
        {"latitude": 23.0, "longitude": 72.0},
        {"latitude": 23.0, "longitude": 72.0, "radius_km": 99999},
    ],
)
async def test_broadcast_returns_422_without_exactly_one_bounded_aim(async_client, people, aim):
    response = await async_client.post(
        ALERTS, headers=auth_header(people["super_admin"]), json={"title": "t", "body": "b", **aim}
    )

    assert response.status_code == 422, response.text


async def test_broadcast_returns_422_for_an_overlong_body(async_client, people):
    response = await async_client.post(
        ALERTS,
        headers=auth_header(people["super_admin"]),
        json={
            "latitude": 10.0,
            "longitude": 10.0,
            "radius_km": 1.0,
            "title": "t",
            "body": "b" * 5000,
        },
    )

    assert response.status_code == 422, response.text


async def test_broadcast_returns_404_for_a_zone_outside_the_area(
    async_client, async_session, people
):
    zone = await _zone(async_session, people["super_admin"], people["place"])

    response = await async_client.post(
        ALERTS,
        headers=auth_header(people["other_ward_admin"]),
        json={"geofence_id": str(zone.id), "title": "Not yours", "body": "x"},
    )

    assert response.status_code == 404, response.text


async def test_broadcast_returns_403_for_a_ward_admin_without_a_ward(async_client, async_session):
    stranded = await make_async_user(async_session, UserRole.WARD_ADMIN, ward_id=None)

    response = await async_client.post(
        ALERTS,
        headers=auth_header(stranded),
        json={"latitude": 10.0, "longitude": 10.0, "radius_km": 1.0, "title": "t", "body": "b"},
    )

    assert response.status_code == 403, response.text


# ── Legacy paths keep their old shapes ────────────────────────────────────────


async def test_legacy_zone_list_and_workers_keep_their_old_shapes(
    async_client, async_session, people
):
    place, admin = people["place"], people["super_admin"]
    zone = await _zone(async_session, admin, place)
    await _worker_at(async_session, place, ZONE_LAT, ZONE_LNG, name="Here")
    headers = auth_header(admin)

    listed = await async_client.get("/admin/geofences", headers=headers, params={"size": 150})
    workers = await async_client.get(f"/admin/geofences/{zone.id}/workers", headers=headers)

    assert listed.status_code == 200, listed.text
    assert {"items", "total", "page", "size"} <= listed.json().keys()
    assert listed.json()["size"] == 150
    assert workers.json()["workers"][0]["stale"] is False
    assert "is_stale" not in workers.json()["workers"][0]


async def test_legacy_broadcast_keeps_its_old_shape_and_history_note(
    async_client, async_session, people
):
    place, admin = people["place"], people["super_admin"]
    zone = await _zone(async_session, admin, place)
    await _resident(async_session, place)
    headers = auth_header(admin)

    sent = await async_client.post(
        "/admin/notifications/geofence",
        headers=headers,
        params={"geofence_id": str(zone.id), "title": "Counted", "body": "x"},
    )
    history = await async_client.get(f"/admin/geofences/{zone.id}/alerts", headers=headers)

    assert sent.status_code == 200, sent.text
    assert sent.json()["citizens_notified"] == 1
    assert sent.json()["citizens_failed"] == 0
    assert sent.json()["geofence"]["radius_km"] == ZONE_RADIUS
    assert history.json()["total"] == 1
    assert "not recorded" in history.json()["history_since"]


@pytest.mark.parametrize(
    "params",
    [
        {"geofence_id": str(uuid.uuid4()), "latitude": 23.0, "longitude": 72.0, "radius_km": 1.0},
        {},
    ],
)
async def test_legacy_broadcast_returns_400_without_exactly_one_aim(async_client, people, params):
    response = await async_client.post(
        "/admin/notifications/geofence",
        headers=auth_header(people["super_admin"]),
        params={"title": "t", "body": "b", **params},
    )

    assert response.status_code == 400, response.text


@pytest.mark.parametrize("params", [{"radius_km": 99999}, {"radius_km": 1, "body": "b" * 5000}])
async def test_legacy_broadcast_returns_422_for_unbounded_input(async_client, people, params):
    response = await async_client.post(
        "/admin/notifications/geofence",
        headers=auth_header(people["super_admin"]),
        params={"latitude": 23.0, "longitude": 72.0, "title": "t", "body": "b", **params},
    )

    assert response.status_code == 422, response.text


async def test_legacy_zone_create_and_edit_return_the_bare_zone(async_client, people):
    headers = auth_header(people["ward_admin"])

    created = await async_client.post("/admin/geofences", headers=headers, json=_new_zone())
    edited = await async_client.patch(
        f"/admin/geofences/{created.json()['id']}", headers=headers, json={"name": "Renamed"}
    )
    deleted = await async_client.delete(f"/admin/geofences/{created.json()['id']}", headers=headers)

    assert created.status_code == 201, created.text
    assert edited.json()["name"] == "Renamed"
    assert deleted.status_code == 204

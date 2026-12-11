"""Admin messages and announcements, on /api/v1/admin and the legacy paths.

Before this:
- any admin could post an announcement to any ward, taluka or district in the state, and one
  with no place was pushed to every citizen (see test_announcement_push_scope.py);
- a district admin did not see the ward announcements of their own district;
- message type, urgency and related resource took any text.

The edit cases are ported from the sync tests in test_announcement_update.py and
test_phase9_performance.py: editing never re-notifies, re-scoping is not an edit, only the
author or the super admin edits.
"""

from datetime import timedelta

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.constants.enums import UserRole
from app.core.time import now_utc
from app.models.announcement_model import Announcement
from app.models.notification_model import Notification
from tests.conftest import auth_header
from tests.support.async_db import make_async_user

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def people(async_session, async_hierarchy):
    return dict(
        place=async_hierarchy,
        ward_admin=await make_async_user(
            async_session, UserRole.WARD_ADMIN, ward_id=async_hierarchy["ward"].id
        ),
        district_admin=await make_async_user(
            async_session, UserRole.DISTRICT_ADMIN, district_id=async_hierarchy["district"].id
        ),
        super_admin=await make_async_user(async_session, UserRole.ADMIN),
        citizen=await make_async_user(async_session),
    )


async def _announcement(async_session, author, **fields):
    defaults = dict(
        title="Water supply interrupted",
        body="Supply will be off from 09:00 to 14:00.",
        author_id=author.id,
        scope="state",
    )
    defaults.update(fields)
    announcement = Announcement(**defaults)
    async_session.add(announcement)
    await async_session.flush()
    return announcement


async def _row(async_session, announcement_id):
    return await async_session.scalar(
        select(Announcement)
        .where(Announcement.id == announcement_id)
        .execution_options(populate_existing=True)
    )


# ── Posting ───────────────────────────────────────────────────────────────────


async def test_a_ward_announcement_fills_in_its_places_and_is_queued(
    async_client, async_session, people
):
    before = await async_session.scalar(select(Notification.id).limit(1))

    response = await async_client.post(
        "/api/v1/admin/announcements",
        headers=auth_header(people["ward_admin"]),
        json={
            "title": "Water cut",
            "body": "Supply off 9-5",
            "scope": "ward",
            "ward_id": str(people["place"]["ward"].id),
        },
    )

    assert response.status_code == 201, response.text
    posted = response.json()["data"]
    assert posted["taluka_id"] == str(people["place"]["taluka"].id)
    assert posted["district_id"] == str(people["place"]["district"].id)
    assert posted["push_dispatched_at"] is None, "the jobs process sends the push"
    assert await async_session.scalar(select(Notification.id).limit(1)) == before


async def test_an_announcement_outside_the_area_returns_403(async_client, people):
    response = await async_client.post(
        "/api/v1/admin/announcements",
        headers=auth_header(people["ward_admin"]),
        json={
            "title": "Elsewhere",
            "body": "Not my ward",
            "scope": "district",
            "district_id": str(people["place"]["other_district"].id),
        },
    )

    assert response.status_code == 403, response.text


@pytest.mark.parametrize(
    ("scope", "status"),
    [("ward", 422), ("state", 403)],
)
async def test_a_ward_scope_needs_a_ward_and_state_is_for_the_super_admin(
    async_client, people, scope, status
):
    response = await async_client.post(
        "/api/v1/admin/announcements",
        headers=auth_header(people["ward_admin"]),
        json={"title": "No place", "body": "Who gets this?", "scope": scope},
    )

    assert response.status_code == status


async def test_a_district_admin_sees_the_ward_announcements_of_their_district(
    async_client, async_session, people
):
    place = people["place"]
    await _announcement(
        async_session,
        people["ward_admin"],
        title="In my district",
        scope="ward",
        ward_id=place["ward"].id,
        taluka_id=place["taluka"].id,
        district_id=place["district"].id,
    )
    await _announcement(
        async_session,
        people["super_admin"],
        title="Elsewhere",
        scope="district",
        district_id=place["other_district"].id,
    )
    await _announcement(async_session, people["super_admin"], title="Everyone")

    response = await async_client.get(
        "/api/v1/admin/announcements", headers=auth_header(people["district_admin"])
    )

    assert {item["title"] for item in response.json()["data"]["items"]} == {
        "In my district",
        "Everyone",
    }


# ── Editing (ported) ──────────────────────────────────────────────────────────


async def test_the_author_edits_without_clearing_the_push_latch(
    async_client, async_session, people
):
    dispatched_at = now_utc() - timedelta(hours=1)
    announcement = await _announcement(
        async_session, people["super_admin"], push_dispatched_at=dispatched_at
    )

    response = await async_client.patch(
        f"/api/v1/admin/announcements/{announcement.id}",
        headers=auth_header(people["super_admin"]),
        json={"title": "Water supply restored", "scope": "ward"},
    )

    assert response.status_code == 200, response.text
    edited = response.json()["data"]
    assert (edited["title"], edited["body"]) == (
        "Water supply restored",
        "Supply will be off from 09:00 to 14:00.",
    )
    assert edited["scope"] == "state", "re-scoping is not an edit"
    assert edited["push_dispatched_at"] is not None, "an edit never re-notifies"


async def test_an_expiry_is_extended_or_cleared_with_an_explicit_null(
    async_client, async_session, people
):
    announcement = await _announcement(
        async_session, people["super_admin"], expires_at=now_utc() + timedelta(days=1)
    )
    headers = auth_header(people["super_admin"])
    later = (now_utc() + timedelta(days=7)).isoformat()

    extended = await async_client.patch(
        f"/api/v1/admin/announcements/{announcement.id}",
        headers=headers,
        json={"expires_at": later},
    )
    cleared = await async_client.patch(
        f"/api/v1/admin/announcements/{announcement.id}", headers=headers, json={"expires_at": None}
    )

    assert extended.json()["data"]["expires_at"] is not None
    assert cleared.json()["data"]["expires_at"] is None


async def test_only_the_author_or_the_super_admin_edits(async_client, async_session, people):
    announcement = await _announcement(async_session, people["ward_admin"])
    body = {"title": "Changed"}

    other = await async_client.patch(
        f"/api/v1/admin/announcements/{announcement.id}",
        headers=auth_header(people["district_admin"]),
        json=body,
    )
    super_admin = await async_client.patch(
        f"/api/v1/admin/announcements/{announcement.id}",
        headers=auth_header(people["super_admin"]),
        json=body,
    )
    citizen = await async_client.patch(
        f"/api/v1/admin/announcements/{announcement.id}",
        headers=auth_header(people["citizen"]),
        json=body,
    )

    assert (other.status_code, super_admin.status_code, citizen.status_code) == (403, 200, 403)


@pytest.mark.parametrize(("body", "status"), [({}, 400), ({"title": ""}, 422)])
async def test_an_empty_or_blank_edit_is_rejected(
    async_client, async_session, people, body, status
):
    announcement = await _announcement(async_session, people["super_admin"])

    response = await async_client.patch(
        f"/api/v1/admin/announcements/{announcement.id}",
        headers=auth_header(people["super_admin"]),
        json=body,
    )

    assert response.status_code == status


async def test_deleting_is_for_the_author_and_an_unknown_one_is_404(
    async_client, async_session, people
):
    announcement = await _announcement(async_session, people["ward_admin"])

    deleted = await async_client.delete(
        f"/api/v1/admin/announcements/{announcement.id}", headers=auth_header(people["ward_admin"])
    )
    missing = await async_client.delete(
        f"/api/v1/admin/announcements/{announcement.id}", headers=auth_header(people["ward_admin"])
    )

    assert (deleted.status_code, missing.status_code) == (204, 404)
    assert await _row(async_session, announcement.id) is None


# ── Messages ──────────────────────────────────────────────────────────────────


async def test_a_message_reaches_the_inbox_and_reading_it_marks_it_read(
    async_client, async_session, people
):
    sender, receiver = people["ward_admin"], people["district_admin"]

    sent = await async_client.post(
        "/api/v1/admin/messages",
        headers=auth_header(sender),
        json={
            "receiver_id": str(receiver.id),
            "subject": "Flooding",
            "body": "Ward 1 is flooded",
            "is_urgent": "urgent",
        },
    )
    unread = await async_client.get(
        "/api/v1/admin/messages/unread-count", headers=auth_header(receiver)
    )
    message_id = sent.json()["data"]["id"]
    opened = await async_client.get(
        f"/api/v1/admin/messages/{message_id}", headers=auth_header(receiver)
    )
    inbox = await async_client.get("/api/v1/admin/messages/inbox", headers=auth_header(receiver))

    assert sent.status_code == 201, sent.text
    assert unread.json()["data"]["unread_count"] == 1
    assert opened.json()["data"]["sender"]["id"] == str(sender.id)
    assert opened.json()["data"]["is_read"] is True
    assert inbox.json()["data"]["items"][0]["sender"]["name"] == sender.name
    assert inbox.json()["data"]["items"][0]["is_read"] is True


async def test_someone_elses_message_is_not_found(async_client, async_session, people):
    sent = await async_client.post(
        "/api/v1/admin/messages",
        headers=auth_header(people["ward_admin"]),
        json={"receiver_id": str(people["district_admin"].id), "subject": "s", "body": "b"},
    )

    response = await async_client.get(
        f"/api/v1/admin/messages/{sent.json()['data']['id']}",
        headers=auth_header(people["super_admin"]),
    )

    assert response.status_code == 404


@pytest.mark.parametrize(
    "change",
    [{"message_type": "gossip"}, {"is_urgent": "whenever"}, {"receiver_id": "self"}],
)
async def test_a_message_must_use_listed_values_and_another_admin(async_client, people, change):
    body = {"receiver_id": str(people["district_admin"].id), "subject": "s", "body": "b", **change}
    if body["receiver_id"] == "self":
        body["receiver_id"] = str(people["ward_admin"].id)

    response = await async_client.post(
        "/api/v1/admin/messages", headers=auth_header(people["ward_admin"]), json=body
    )

    assert response.status_code == 422


@pytest_asyncio.fixture
async def chain(async_session, async_hierarchy):
    """Admins of the first ward's chain, the same roles in the other district, and two super
    admins. The ward admin has only their ward recorded, as many do."""
    place = async_hierarchy

    async def admin(role, name, **fields):
        return await make_async_user(async_session, role, name=name, **fields)

    return dict(
        ward=await admin(UserRole.WARD_ADMIN, "Ward A", ward_id=place["ward"].id),
        taluka=await admin(
            UserRole.TALUKA_ADMIN,
            "Taluka A",
            taluka_id=place["taluka"].id,
            district_id=place["district"].id,
        ),
        district=await admin(
            UserRole.DISTRICT_ADMIN, "District A", district_id=place["district"].id
        ),
        other_ward=await admin(UserRole.WARD_ADMIN, "Ward B", ward_id=place["other_ward"].id),
        other_taluka=await admin(
            UserRole.TALUKA_ADMIN,
            "Taluka B",
            taluka_id=place["other_taluka"].id,
            district_id=place["other_district"].id,
        ),
        other_district=await admin(
            UserRole.DISTRICT_ADMIN, "District B", district_id=place["other_district"].id
        ),
        super_admin=await admin(UserRole.ADMIN, "State A"),
        other_super_admin=await admin(UserRole.ADMIN, "State B"),
        removed_super_admin=await admin(UserRole.ADMIN, "State Gone", is_active=False),
    )


async def _recipient_names(async_client, admin) -> list[str]:
    response = await async_client.get(
        "/api/v1/admin/messages/recipients", headers=auth_header(admin)
    )
    assert response.status_code == 200, response.text
    return [recipient["name"] for recipient in response.json()["data"]]


@pytest.mark.parametrize(
    ("caller", "expected"),
    [
        ("ward", ["State A", "State B", "District A", "Taluka A"]),
        ("taluka", ["State A", "State B", "District A", "Ward A"]),
        ("district", ["State A", "State B", "Taluka A", "Ward A"]),
        (
            "super_admin",
            ["State B", "District A", "District B", "Taluka A", "Taluka B", "Ward A", "Ward B"],
        ),
    ],
)
async def test_message_recipients_list_the_chain_up_and_the_area_below_for_each_role(
    async_client, chain, caller, expected
):
    """B77, B80: ward admins had no recipients, and nobody could write upward."""
    assert await _recipient_names(async_client, chain[caller]) == expected


async def test_message_recipients_show_role_and_place_but_no_contact_details(async_client, chain):
    response = await async_client.get(
        "/api/v1/admin/messages/recipients", headers=auth_header(chain["ward"])
    )

    by_name = {recipient["name"]: recipient for recipient in response.json()["data"]}
    assert set(by_name["Taluka A"]) == {"id", "name", "role", "place_name"}
    assert (by_name["Taluka A"]["role"], by_name["Taluka A"]["place_name"]) == (
        "taluka_admin",
        "Test Taluka",
    )
    assert by_name["State A"]["place_name"] is None


async def test_send_message_returns_403_for_an_admin_outside_the_chain_and_area(
    async_client, chain
):
    upward = await async_client.post(
        "/api/v1/admin/messages",
        headers=auth_header(chain["ward"]),
        json={"receiver_id": str(chain["district"].id), "subject": "Help", "body": "Flooding"},
    )
    elsewhere = await async_client.post(
        "/api/v1/admin/messages",
        headers=auth_header(chain["ward"]),
        json={"receiver_id": str(chain["other_district"].id), "subject": "s", "body": "b"},
    )

    assert upward.status_code == 201, upward.text
    assert elsewhere.status_code == 403


async def test_send_message_allows_a_reply_to_an_admin_who_wrote_from_outside_the_chain(
    async_client, async_session, chain
):
    from app.models.admin_message_model import AdminMessage

    async_session.add(
        AdminMessage(
            sender_id=chain["other_district"].id,
            receiver_id=chain["ward"].id,
            subject="Heads up",
            body="Flood water is heading your way",
        )
    )
    await async_session.flush()

    reply = await async_client.post(
        "/api/v1/admin/messages",
        headers=auth_header(chain["ward"]),
        json={"receiver_id": str(chain["other_district"].id), "subject": "Re", "body": "Thanks"},
    )

    assert reply.status_code == 201, reply.text

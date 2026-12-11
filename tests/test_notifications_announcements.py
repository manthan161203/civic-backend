"""Notifications, ward subscriptions, announcements and push tokens (B23).

Before this:
- a device token was never cleared: not on sign-out, a password change, account
  deletion or deactivation, and a second account on the same phone left it on the
  first, whose pushes kept arriving there;
- a token Firebase had retired was retried until the last attempt, every time;
- subscribing to a ward told nobody anything: the subscriber push was never called;
- the subscription limit was counted and then inserted, so parallel requests passed it;
- the app asks for announcements without naming a place, and only state-wide ones came
  back, never the citizen's own ward, taluka or district.
"""

import uuid

import pytest
from sqlalchemy import select

from app.constants.enums import UserRole
from app.core.time import now_utc
from app.models.announcement_model import Announcement
from app.models.location_model import Ward
from app.models.notification_model import Notification
from app.models.outbox_message_model import OutboxMessage
from app.models.user_model import User
from app.models.ward_subscription_model import WardSubscription
from app.services.token_service import end_all_sessions, issue_token_pair
from tests.conftest import auth_header
from tests.support.async_db import make_async_user

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio

NEW_ISSUE = {
    "issue_type": "pothole",
    "description": "deep pothole after the rain",
    "latitude": 23.11,
    "longitude": 72.61,
}


async def _user_row(async_session, user_id):
    return await async_session.scalar(
        select(User).where(User.id == user_id).execution_options(populate_existing=True)
    )


async def _notify(async_session, user, title, *, is_read=False):
    notification = Notification(
        user_id=user.id, title=title, body="body", type="system", is_read=is_read
    )
    async_session.add(notification)
    await async_session.flush()
    return notification


async def _ward(async_session, taluka, number):
    ward = Ward(id=uuid.uuid4(), name=f"Ward {number}", ward_number=number, taluka_id=taluka.id)
    async_session.add(ward)
    await async_session.flush()
    return ward


# ── Inbox ─────────────────────────────────────────────────────────────────────


async def test_inbox_lists_only_your_own_newest_first_with_a_total(async_client, async_session):
    me = await make_async_user(async_session)
    other = await make_async_user(async_session)
    await _notify(async_session, me, "first")
    await _notify(async_session, me, "second", is_read=True)
    await _notify(async_session, other, "not mine")

    everything = await async_client.get("/api/v1/me/notifications", headers=auth_header(me))
    unread = await async_client.get(
        "/api/v1/me/notifications", params={"unread_only": True}, headers=auth_header(me)
    )
    count = await async_client.get("/api/v1/me/notifications/count", headers=auth_header(me))

    page = everything.json()["data"]
    assert page["total"] == 2
    assert {item["title"] for item in page["items"]} == {"first", "second"}
    assert [item["title"] for item in unread.json()["data"]["items"]] == ["first"]
    assert count.json()["data"] == {"unread": 1, "total": 2}


async def test_inbox_cannot_read_or_delete_someone_elses_notification(async_client, async_session):
    me = await make_async_user(async_session)
    theirs = await _notify(async_session, await make_async_user(async_session), "theirs")

    marked = await async_client.post(
        f"/api/v1/me/notifications/{theirs.id}/read", headers=auth_header(me)
    )
    deleted = await async_client.delete(
        f"/api/v1/me/notifications/{theirs.id}", headers=auth_header(me)
    )

    assert marked.status_code == 404
    assert deleted.status_code == 404
    row = await async_session.scalar(
        select(Notification)
        .where(Notification.id == theirs.id)
        .execution_options(populate_existing=True)
    )
    assert row is not None and row.is_read is False


async def test_inbox_bulk_actions_touch_only_your_own(async_client, async_session):
    me = await make_async_user(async_session)
    other = await make_async_user(async_session)
    await _notify(async_session, me, "mine")
    await _notify(async_session, other, "theirs")

    marked = await async_client.post("/api/v1/me/notifications/read-all", headers=auth_header(me))
    deleted = await async_client.delete("/api/v1/me/notifications", headers=auth_header(me))

    assert marked.json()["data"] == {"count": 1}
    assert deleted.json()["data"] == {"count": 1}
    remaining = await async_client.get("/api/v1/me/notifications/count", headers=auth_header(other))
    assert remaining.json()["data"] == {"unread": 1, "total": 1}


# ── Ward subscriptions ────────────────────────────────────────────────────────


async def test_following_a_ward_twice_is_one_subscription(
    async_client, async_session, async_hierarchy
):
    citizen = await make_async_user(async_session)
    ward_id = async_hierarchy["ward"].id

    first = await async_client.put(
        f"/api/v1/me/ward-subscriptions/{ward_id}", headers=auth_header(citizen)
    )
    second = await async_client.put(
        f"/api/v1/me/ward-subscriptions/{ward_id}", headers=auth_header(citizen)
    )
    listed = await async_client.get("/api/v1/me/ward-subscriptions", headers=auth_header(citizen))

    assert first.status_code == second.status_code == 200
    assert [item["ward_name"] for item in listed.json()["data"]] == ["Test Ward"]


async def test_following_more_than_the_limit_returns_400(
    async_client, async_session, async_hierarchy, monkeypatch
):
    from app.services import ward_subscription_service

    monkeypatch.setattr(ward_subscription_service, "MAX_WARD_SUBSCRIPTIONS", 1)
    citizen = await make_async_user(async_session)
    headers = auth_header(citizen)

    await async_client.put(
        f"/api/v1/me/ward-subscriptions/{async_hierarchy['ward'].id}", headers=headers
    )
    over = await async_client.put(
        f"/api/v1/me/ward-subscriptions/{async_hierarchy['other_ward'].id}", headers=headers
    )

    assert over.status_code == 400


async def test_a_new_issue_pushes_to_the_wards_subscribers(
    async_client, async_session, async_hierarchy
):
    ward = async_hierarchy["ward"]
    follower = await make_async_user(async_session, fcm_token="follower-device")
    async_session.add(WardSubscription(user_id=follower.id, ward_id=ward.id))
    reporter = await make_async_user(async_session)
    await async_session.flush()

    response = await async_client.post(
        "/api/v1/issues",
        headers=auth_header(reporter),
        json={**NEW_ISSUE, "ward_id": str(ward.id)},
    )

    assert response.status_code == 201, response.text
    pushes = {
        message.payload.get("token"): message.payload
        for message in (await async_session.scalars(select(OutboxMessage))).all()
    }
    assert "follower-device" in pushes
    # B42: a tapped push opened nothing, because it did not say which issue it was about.
    assert pushes["follower-device"]["data"] == {
        "issue_id": response.json()["data"]["id"],
        "action_type": "open_issue",
    }


# ── Announcements ─────────────────────────────────────────────────────────────


async def test_a_citizen_sees_their_own_places_and_followed_wards_by_default(
    async_client, async_session, async_hierarchy
):
    home = async_hierarchy["ward"]
    followed = await _ward(async_session, async_hierarchy["other_taluka"], 7)
    elsewhere = await _ward(async_session, async_hierarchy["other_taluka"], 8)
    citizen = await make_async_user(async_session, ward_id=home.id)
    async_session.add(WardSubscription(user_id=citizen.id, ward_id=followed.id))
    author = await make_async_user(async_session, UserRole.ADMIN)
    for title, scope, place in (
        ("state", "state", {}),
        ("home ward", "ward", {"ward_id": home.id}),
        ("home taluka", "taluka", {"taluka_id": async_hierarchy["taluka"].id}),
        ("home district", "district", {"district_id": async_hierarchy["district"].id}),
        ("followed ward", "ward", {"ward_id": followed.id}),
        ("another ward", "ward", {"ward_id": elsewhere.id}),
    ):
        async_session.add(
            Announcement(title=title, body="b", scope=scope, author_id=author.id, **place)
        )
    async_session.add(
        Announcement(
            title="expired", body="b", scope="state", author_id=author.id, expires_at=now_utc()
        )
    )
    await async_session.flush()

    current = await async_client.get("/api/v1/announcements", headers=auth_header(citizen))

    expected = {"state", "home ward", "home taluka", "home district", "followed ward"}
    assert {item["title"] for item in current.json()["data"]["items"]} == expected
    home_item = next(
        item for item in current.json()["data"]["items"] if item["title"] == "home ward"
    )
    assert home_item["ward_name"] == "Test Ward"


async def test_announcement_reaches_only_its_own_scope_when_it_carries_its_parent_places(
    async_client, async_session, async_hierarchy
):
    """B84: a ward announcement carries its taluka and district, and the reader filter matched
    those ids whatever the scope, so the whole district saw it; a taluka one leaked the same."""
    taluka, district = async_hierarchy["taluka"], async_hierarchy["district"]
    ward_one = async_hierarchy["ward"]
    ward_two = await _ward(async_session, taluka, 2)
    other_taluka_in_district = async_hierarchy["other_taluka"]
    other_taluka_in_district.district_id = district.id
    ward_three = await _ward(async_session, other_taluka_in_district, 3)
    author = await make_async_user(async_session, UserRole.ADMIN)
    places = {"ward_id": ward_one.id, "taluka_id": taluka.id, "district_id": district.id}
    for title, scope, place in (
        ("ward one only", "ward", places),
        ("taluka only", "taluka", {"taluka_id": taluka.id, "district_id": district.id}),
        ("district", "district", {"district_id": district.id}),
    ):
        async_session.add(
            Announcement(title=title, body="b", scope=scope, author_id=author.id, **place)
        )
    await async_session.flush()

    async def titles_for(ward):
        citizen = await make_async_user(
            async_session, ward_id=ward.id, taluka_id=ward.taluka_id, district_id=district.id
        )
        response = await async_client.get("/api/v1/announcements", headers=auth_header(citizen))
        assert response.status_code == 200, response.text
        return {item["title"] for item in response.json()["data"]["items"]}

    assert await titles_for(ward_one) == {"ward one only", "taluka only", "district"}
    assert await titles_for(ward_two) == {"taluka only", "district"}
    assert await titles_for(ward_three) == {"district"}


async def test_a_citizen_naming_a_taluka_or_an_unfollowed_ward_gets_403(
    async_client, async_session, async_hierarchy
):
    citizen = await make_async_user(async_session, ward_id=async_hierarchy["ward"].id)
    headers = auth_header(citizen)

    by_taluka = await async_client.get(
        "/api/v1/announcements",
        params={"taluka_id": str(async_hierarchy["taluka"].id)},
        headers=headers,
    )
    by_ward = await async_client.get(
        "/api/v1/announcements",
        params={"ward_id": str(async_hierarchy["other_ward"].id)},
        headers=headers,
    )

    assert by_taluka.status_code == 403
    assert by_ward.status_code == 403


# ── Push tokens ───────────────────────────────────────────────────────────────


async def test_signing_out_clears_the_device_token(async_client, async_session):
    user = await make_async_user(async_session, fcm_token="phone-a")
    tokens = issue_token_pair(async_session, user.id)
    await async_session.flush()

    response = await async_client.post(
        "/api/v1/auth/logout", json={"refresh_token": tokens.refresh_token}
    )

    assert response.status_code in (200, 204), response.text
    assert (await _user_row(async_session, user.id)).fcm_token is None


async def test_a_second_account_on_the_phone_takes_the_token_from_the_first(
    async_client, async_session
):
    first = await make_async_user(async_session, fcm_token="shared-phone")
    second = await make_async_user(async_session)

    response = await async_client.patch(
        "/api/v1/me", headers=auth_header(second), json={"fcm_token": "shared-phone"}
    )

    assert response.status_code == 200, response.text
    assert (await _user_row(async_session, first.id)).fcm_token is None
    assert (await _user_row(async_session, second.id)).fcm_token == "shared-phone"


async def test_ending_every_session_clears_the_device_token(async_session):
    user = await make_async_user(async_session, fcm_token="phone-b")

    await end_all_sessions(async_session, user.id)
    await async_session.flush()

    assert (await _user_row(async_session, user.id)).fcm_token is None

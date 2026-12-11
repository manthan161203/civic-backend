"""Push notifications and status SMS leave through the outbox, never inside a request.

Before this, `notify` called Firebase and the status SMS called MSG91 synchronously
inside the request (through `session.run_sync`, on the event loop): an SOS near N
citizens made N blocking Firebase calls and stalled the API worker for all of them.
Messages are now rows in `outbox_messages`, written in the same transaction as the
notification, and the jobs process delivers them with retries.
"""

import uuid
from datetime import timedelta
from unittest.mock import MagicMock

import pytest
from sqlalchemy import func, select

from app.constants.enums import UserRole
from app.constants.outbox import OUTBOX_MAX_ATTEMPTS, OutboxKind, OutboxStatus
from app.core.config import settings
from app.core.time import now_utc
from app.models.outbox_message_model import OutboxMessage
from app.services import notification_service, outbox_service
from tests.conftest import auth_header
from tests.support.async_db import make_async_user

pytest_plugins = ["tests.support.async_db"]

SOS_LATITUDE, SOS_LONGITUDE = 23.0225, 72.5714


@pytest.fixture
def firebase_send(monkeypatch):
    """The real push backend, with Firebase itself replaced by a mock."""
    monkeypatch.setattr(settings, "PUSH_BACKEND", "fcm")
    monkeypatch.setattr(notification_service, "_init_firebase", lambda: True)
    send = MagicMock(return_value="projects/test/messages/1")
    monkeypatch.setattr("firebase_admin.messaging.send", send)
    return send


@pytest.mark.asyncio
@pytest.mark.usefixtures("covered_ward")
async def test_sos_report_makes_no_push_call_inside_the_request(
    async_client, async_session, firebase_send
):
    reporter = await make_async_user(async_session)
    for index in range(3):
        await make_async_user(
            async_session,
            latitude=SOS_LATITUDE + 0.001 * index,
            longitude=SOS_LONGITUDE,
            fcm_token=f"device-token-{index}",
        )

    response = await async_client.post(
        "/api/v1/issues",
        headers=auth_header(reporter),
        json={
            "issue_type": "pothole",
            "description": "open manhole on the main road",
            "latitude": SOS_LATITUDE,
            "longitude": SOS_LONGITUDE,
            "is_sos": True,
        },
    )

    assert response.status_code == 201, response.text
    assert firebase_send.call_count == 0
    queued = await async_session.scalar(
        select(func.count()).select_from(OutboxMessage).where(OutboxMessage.kind == OutboxKind.PUSH)
    )
    assert queued == 3

    delivered = await async_session.run_sync(lambda db: outbox_service.drain_outbox(db))
    assert delivered == 3
    assert firebase_send.call_count == 3


@pytest.mark.asyncio
async def test_status_sms_is_queued_not_sent_during_auto_assignment(
    async_client, async_session, async_hierarchy, monkeypatch
):
    monkeypatch.setattr(settings, "SMS_BACKEND", "msg91")
    monkeypatch.setattr(settings, "MSG91_API_KEY", "test-key")  # pragma: allowlist secret
    monkeypatch.setattr(settings, "MSG91_STATUS_FLOW_ID_EN", "test-status-flow")
    http_post = MagicMock()
    monkeypatch.setattr("httpx.Client.post", http_post)
    reporter = await make_async_user(async_session)
    await make_async_user(
        async_session,
        UserRole.WORKER,
        ward_id=async_hierarchy["ward"].id,
        is_online=True,
        is_available=True,
        latitude=22.3,
        longitude=71.2,
    )

    response = await async_client.post(
        "/api/v1/issues",
        headers=auth_header(reporter),
        json={
            "issue_type": "garbage",
            "description": "garbage not collected for a week",
            "latitude": 22.3,
            "longitude": 71.2,
            "ward_id": str(async_hierarchy["ward"].id),
        },
    )

    assert response.status_code == 201, response.text
    assert response.json()["data"]["assigned_worker_id"] is not None
    assert http_post.call_count == 0
    queued = await async_session.scalar(
        select(func.count()).select_from(OutboxMessage).where(OutboxMessage.kind == OutboxKind.SMS)
    )
    assert queued == 1


def _queue_pushes(db, count: int) -> None:
    for index in range(count):
        outbox_service.queue_push(db, token=f"token-{index}", title="Title", body="Body")


def test_drain_delivers_each_message_once_and_retries_a_failure_later(db, monkeypatch):
    _queue_pushes(db, 3)
    delivered_to = []

    def deliver(token, title, body, data=None):
        # token-1 fails on its first attempt only.
        is_first_try_of_token_1 = token == "token-1" and "token-1" not in delivered_to
        delivered_to.append(token)
        return not is_first_try_of_token_1

    monkeypatch.setattr(notification_service, "deliver_push", deliver)
    now = now_utc()

    first = outbox_service.drain_outbox(db, now=now)
    again_at_once = outbox_service.drain_outbox(db, now=now)
    after_the_backoff = outbox_service.drain_outbox(db, now=now + timedelta(hours=2))

    assert first == 2
    assert again_at_once == 0
    assert after_the_backoff == 1
    assert sorted(delivered_to) == ["token-0", "token-1", "token-1", "token-2"]


def test_drain_picks_up_a_message_a_crashed_drainer_left_in_flight(db, monkeypatch):
    monkeypatch.setattr(notification_service, "deliver_push", lambda *args, **kwargs: True)
    outbox_service.queue_push(db, token="token-x", title="Title", body="Body")
    message = db.scalars(select(OutboxMessage)).one()
    message.status = OutboxStatus.SENDING
    message.claimed_at = now_utc() - timedelta(hours=1)
    db.flush()

    assert outbox_service.drain_outbox(db) == 1


def test_message_is_given_up_after_the_last_attempt(db, monkeypatch):
    monkeypatch.setattr(notification_service, "deliver_push", lambda *args, **kwargs: False)
    outbox_service.queue_push(db, token="token-y", title="Title", body="Body")
    now = now_utc()

    for attempt in range(OUTBOX_MAX_ATTEMPTS):
        outbox_service.drain_outbox(db, now=now + timedelta(days=attempt + 1))

    message = db.scalars(select(OutboxMessage)).one()
    assert message.status == OutboxStatus.DEAD
    assert message.attempts == OUTBOX_MAX_ATTEMPTS


def test_delivered_message_keeps_no_phone_or_device_token(db, monkeypatch):
    monkeypatch.setattr(notification_service, "deliver_push", lambda *args, **kwargs: True)
    outbox_service.queue_push(db, token="secret-device-token", title="Title", body="Body")

    outbox_service.drain_outbox(db)

    message = db.scalars(select(OutboxMessage)).one()
    assert message.status == OutboxStatus.SENT
    assert message.payload == {}


def test_same_dedupe_key_is_queued_once(db):
    key = f"announcement:{uuid.uuid4()}:user-1"
    outbox_service.queue_push(db, token="t", title="T", body="B", dedupe_key=key)
    outbox_service.queue_push(db, token="t", title="T", body="B", dedupe_key=key)

    assert db.scalar(select(func.count()).select_from(OutboxMessage)) == 1

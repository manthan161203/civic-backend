"""Push delivery and alerts that never reached anyone (sync session, the jobs process side).

- A device token Firebase had retired was retried until the last attempt and never
  cleared, so every later push to that account failed the same way (B23).
- A deactivated account kept its token, so its pushes still arrived (B23); that is tested
  with the deactivate routes in test_admin_workers.py and test_admin_people.py.
- Auto-assignment's "needs a worker by hand" alert had no message template and used the
  type "alert", which the database does not have; it was never saved and the admins never
  saw it.
"""

import uuid

from app.models.notification_model import Notification
from app.models.outbox_message_model import OutboxMessage
from app.services import notification_service
from app.services.geo_service import auto_assign
from app.services.outbox_service import PushTokenGoneError, drain_outbox, queue_push
from tests.conftest import make_user
from tests.test_phase8_endpoints import _make_issue


def test_a_retired_token_is_dropped_after_one_try_and_cleared(db, monkeypatch):
    user = make_user(db, "citizen", fcm_token="retired-device")
    queue_push(db, token="retired-device", title="t", body="b")

    def retired(*args, **kwargs):
        raise PushTokenGoneError("gone")

    monkeypatch.setattr(notification_service, "deliver_push", retired)

    drain_outbox(db)

    message = db.query(OutboxMessage).one()
    assert (message.status, message.attempts) == ("dead", 1)
    db.refresh(user)
    assert user.fcm_token is None


def test_an_issue_with_no_worker_alerts_the_super_admins(db):
    admin = make_user(db, "admin")
    reporter = make_user(db, "citizen")
    issue = _make_issue(db, reporter, id=uuid.uuid4())

    assert auto_assign(issue, db) is False

    alerts = db.query(Notification).filter(Notification.user_id == admin.id).all()
    assert [alert.type for alert in alerts] == ["system"]


def test_a_push_about_an_issue_carries_its_id_action_and_notification(db):
    """B42: the push data carried only a map location, so a tapped push opened nothing."""
    user = make_user(db, "citizen", fcm_token="device-b42")
    issue = _make_issue(db, user, id=uuid.uuid4())

    default_action = notification_service.notify(
        db, str(user.id), "t", "b", "status_update", issue_id=str(issue.id), fcm_token="device-b42"
    )
    named_action = notification_service.notify_localized(
        db,
        user,
        key="in_progress",
        notification_type="status_update",
        issue_id=str(issue.id),
        action_type="rate_issue",
        issue_type="pothole",
        ward="Ward 1",
    )

    pushes = [message.payload["data"] for message in db.query(OutboxMessage).all()]
    assert sorted(pushes, key=lambda data: data["action_type"]) == [
        {
            "notification_id": str(default_action.id),
            "issue_id": str(issue.id),
            "action_type": "open_issue",
        },
        {
            "notification_id": str(named_action.id),
            "issue_id": str(issue.id),
            "action_type": "rate_issue",
        },
    ]
    assert all(isinstance(value, str) for data in pushes for value in data.values())

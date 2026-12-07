"""The jobs process pushes a ward, taluka or district announcement only to that place.

One with no place fell through to the state-wide branch and was pushed to every citizen.
"""

import uuid

from app.jobs.announcement_push_job import run_announcement_push_pass
from app.models.announcement_model import Announcement
from app.models.notification_model import Notification
from tests.conftest import make_user


def test_a_ward_announcement_with_no_ward_reaches_nobody(db, super_admin):
    citizens = [make_user(db, "citizen") for _ in range(3)]
    announcement = Announcement(
        id=uuid.uuid4(), title="Stray", body="No ward", author_id=super_admin.id, scope="ward"
    )
    db.add(announcement)
    db.flush()

    run_announcement_push_pass(db)

    notified = (
        db.query(Notification)
        .filter(Notification.user_id.in_([citizen.id for citizen in citizens]))
        .count()
    )
    assert notified == 0

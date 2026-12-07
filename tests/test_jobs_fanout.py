"""Announcement fan-out reaches everyone exactly once, and escalations stay inside the area.

The announcement pass notified the first 500 recipients and then marked the
announcement sent, so everyone after them was never told; a failure halfway through
sent the first part again on the next cycle; and a district announcement compared
`users.district_id`, which citizens who only chose a ward do not have. The escalation
pass alerted every district admin in the state at level 3, and every ward or taluka
admin when it could not match the issue's area at levels 1 and 2.
"""

import uuid
from datetime import timedelta

from sqlalchemy import func, select

from app.core.time import now_utc
from app.jobs import announcement_push_job
from app.jobs.announcement_push_job import run_announcement_push_pass
from app.jobs.escalation_job import run_escalation_pass
from app.models.announcement_model import Announcement
from app.models.notification_model import Notification
from tests.conftest import make_user


def _announcement(db, author, **fields):
    announcement = Announcement(
        id=uuid.uuid4(),
        title="Water cut",
        body="No water on Sunday from 9 to 12.",
        author_id=author.id,
        **fields,
    )
    db.add(announcement)
    db.flush()
    return announcement


def _notified_user_ids(db) -> list:
    return list(db.scalars(select(Notification.user_id).where(Notification.type == "system")))


def test_announcement_reaches_every_citizen_beyond_the_first_page(db, hierarchy, super_admin):
    citizens = [make_user(db, "citizen", ward_id=hierarchy["ward"].id) for _ in range(5)]
    _announcement(db, super_admin, scope="ward", ward_id=hierarchy["ward"].id)

    run_announcement_push_pass(db, batch_size=2)

    assert sorted(_notified_user_ids(db)) == sorted(citizen.id for citizen in citizens)


def test_announcement_retry_after_a_failure_tells_nobody_twice(
    db, hierarchy, super_admin, monkeypatch
):
    citizens = [make_user(db, "citizen", ward_id=hierarchy["ward"].id) for _ in range(4)]
    announcement = _announcement(db, super_admin, scope="ward", ward_id=hierarchy["ward"].id)
    deliver_one = announcement_push_job._notify_recipient
    calls = 0

    def fail_on_the_third_recipient(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 3:
            raise RuntimeError("provider down")
        return deliver_one(*args, **kwargs)

    monkeypatch.setattr(announcement_push_job, "_notify_recipient", fail_on_the_third_recipient)
    run_announcement_push_pass(db, batch_size=2)
    monkeypatch.undo()
    db.refresh(announcement)
    assert announcement.push_dispatched_at is None

    run_announcement_push_pass(db, batch_size=2)

    notified = _notified_user_ids(db)
    assert sorted(notified) == sorted(citizen.id for citizen in citizens)


def test_district_announcement_reaches_citizens_who_only_chose_a_ward(db, hierarchy, super_admin):
    ward_only_citizen = make_user(db, "citizen", ward_id=hierarchy["ward"].id)
    _announcement(db, super_admin, scope="district", district_id=hierarchy["district"].id)

    run_announcement_push_pass(db)

    assert _notified_user_ids(db) == [ward_only_citizen.id]


def _aged_issue(db, reporter, *, age_hours, **fields):
    from app.models.issue_model import Issue

    issue = Issue(
        id=uuid.uuid4(),
        reporter_id=reporter.id,
        issue_type="pothole",
        description="aged issue",
        latitude=23.02,
        longitude=72.57,
        status="open",
        priority="medium",
        severity="medium",
        before_photos=[],
        after_photos=[],
        created_at=now_utc() - timedelta(hours=age_hours),
        **fields,
    )
    db.add(issue)
    db.flush()
    return issue


def _alerted(db, *admins) -> dict:
    alerted = set(db.scalars(select(Notification.user_id)))
    return {admin.id: admin.id in alerted for admin in admins}


def test_district_escalation_alerts_only_the_issues_district(db, hierarchy, citizen, super_admin):
    own = make_user(db, "district_admin", district_id=hierarchy["district"].id)
    other = make_user(db, "district_admin", district_id=hierarchy["other_district"].id)
    _aged_issue(db, citizen, age_hours=24 * 30, ward_id=hierarchy["ward"].id)

    run_escalation_pass(db)

    assert _alerted(db, own, other, super_admin) == {
        own.id: True,
        other.id: False,
        super_admin.id: True,
    }


def test_ward_escalation_of_an_issue_without_a_ward_alerts_only_super_admins(
    db, hierarchy, citizen, super_admin, ward_admin
):
    _aged_issue(db, citizen, age_hours=80)

    run_escalation_pass(db)

    assert _alerted(db, ward_admin, super_admin) == {ward_admin.id: False, super_admin.id: True}


def test_taluka_escalation_never_falls_back_to_every_taluka_admin(
    db, hierarchy, citizen, super_admin
):
    other_taluka_admin = make_user(db, "taluka_admin", taluka_id=hierarchy["other_taluka"].id)
    _aged_issue(db, citizen, age_hours=24 * 7, ward_id=hierarchy["ward"].id)

    run_escalation_pass(db)

    assert _alerted(db, other_taluka_admin, super_admin) == {
        other_taluka_admin.id: False,
        super_admin.id: True,
    }


def test_escalation_counts_notifications_once_per_admin(db, hierarchy, citizen, super_admin):
    _aged_issue(db, citizen, age_hours=24 * 30, ward_id=hierarchy["ward"].id)

    run_escalation_pass(db)

    alerts = db.scalar(
        select(func.count()).select_from(Notification).where(Notification.user_id == super_admin.id)
    )
    assert alerts == 1

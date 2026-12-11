"""How an issue's type reads in notifications ("A other issue has been assigned to you")."""

import pytest

from app.services.notification_service import _localize
from app.utils.issue_type_label import build_issue_type_label, with_indefinite_article


@pytest.mark.parametrize(
    ("issue_type", "custom_label", "expected"),
    [
        ("other", "Broken bench", "Broken bench"),
        ("other", "  ", "civic"),
        ("other", None, "civic"),
        ("street_light", None, "street light"),
        ("pothole", None, "pothole"),
        (None, None, "civic"),
    ],
)
def test_build_issue_type_label_reads_as_words_when_given_a_code(
    issue_type, custom_label, expected
):
    assert build_issue_type_label(issue_type, custom_label) == expected


def test_with_indefinite_article_uses_an_when_the_label_starts_with_a_vowel():
    assert with_indefinite_article("electricity outage") == "an electricity outage"
    assert with_indefinite_article("pothole") == "a pothole"
    assert with_indefinite_article("open drain", is_sentence_start=True) == "An open drain"


def test_assignment_notification_reads_the_custom_label_when_the_type_is_other():
    _title, body = _localize(
        "en", "assignment", issue_type=build_issue_type_label("other", "broken bench"), ward="W1"
    )

    assert body == "A broken bench issue has been assigned to you in W1."


def test_assignment_notification_uses_an_when_the_type_starts_with_a_vowel():
    _title, body = _localize(
        "en", "assignment", issue_type=build_issue_type_label("electricity_outage"), ward="W1"
    )

    assert body == "An electricity outage issue has been assigned to you in W1."


def test_escalation_notification_names_the_custom_label_when_the_type_is_other(db, citizen):
    from datetime import timedelta

    from app.core.time import now_utc
    from app.jobs.escalation_job import run_escalation_pass
    from app.models.issue_model import Issue
    from app.models.notification_model import Notification
    from tests.conftest import make_user

    admin = make_user(db, role="admin")
    issue = Issue(
        reporter_id=citizen.id,
        issue_type="other",
        custom_issue_type_label="broken bench",
        description="bench",
        latitude=23.02,
        longitude=72.57,
        status="open",
        priority="medium",
        severity="medium",
        before_photos=[],
        after_photos=[],
        created_at=now_utc() - timedelta(hours=100),
    )
    db.add(issue)
    db.flush()

    run_escalation_pass(db)

    [notification] = db.query(Notification).filter(Notification.user_id == admin.id).all()
    assert "broken bench" in notification.body
    assert "other" not in notification.body


def test_reopened_alert_reads_neutrally_when_an_admin_or_citizen_reopens():
    """The text said "reopened by the citizen" even when an admin reopened the issue."""
    for language in ("en", "hi", "gu"):
        _title, body = _localize(
            language, "reopened", issue_id_short="ab12cd34", issue_type="pothole", ward="W1"
        )
        assert "citizen" not in body
        assert "नागरिक" not in body and "નાગરિક" not in body

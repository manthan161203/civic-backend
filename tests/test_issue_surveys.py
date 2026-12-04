"""Satisfaction surveys on /api/v1 and the legacy paths (B19).

Before this, the super admin could answer the survey for any issue, a parallel repeat
answered 500 (check-then-insert), and the admin stats returned every survey in the
jurisdiction with the citizen's id, unpaginated.
"""

import uuid

import pytest

from app.constants.enums import UserRole
from app.models.satisfaction_survey_model import SatisfactionSurvey
from tests.conftest import auth_header
from tests.support.async_db import make_async_issue, make_async_user

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio

ANSWERS = {"fully_resolved": True, "speed_rating": 3, "would_report_again": True}


async def _survey(async_session, issue, citizen, feedback="good"):
    survey = SatisfactionSurvey(
        id=uuid.uuid4(),
        issue_id=issue.id,
        citizen_id=citizen.id,
        fully_resolved=True,
        speed_rating=3,
        would_report_again=True,
        feedback=feedback,
    )
    async_session.add(survey)
    await async_session.flush()
    return survey


async def test_the_reporter_answers_once_and_a_repeat_is_a_conflict(async_client, async_session):
    reporter = await make_async_user(async_session)
    issue = await make_async_issue(async_session, reporter, status="resolved")

    first = await async_client.post(
        f"/api/v1/issues/{issue.id}/survey", headers=auth_header(reporter), json=ANSWERS
    )
    repeat = await async_client.post(
        f"/issues/{issue.id}/survey", headers=auth_header(reporter), json=ANSWERS
    )

    assert first.status_code == 201, first.text
    assert repeat.status_code == 409


async def test_the_super_admin_cannot_answer_for_a_citizen(async_client, async_session):
    reporter = await make_async_user(async_session)
    super_admin = await make_async_user(async_session, UserRole.ADMIN)
    issue = await make_async_issue(async_session, reporter, status="resolved")

    response = await async_client.post(
        f"/api/v1/issues/{issue.id}/survey", headers=auth_header(super_admin), json=ANSWERS
    )

    assert response.status_code == 403


async def test_a_survey_waits_for_the_resolution(async_client, async_session):
    reporter = await make_async_user(async_session)
    issue = await make_async_issue(async_session, reporter, status="open")

    response = await async_client.post(
        f"/api/v1/issues/{issue.id}/survey", headers=auth_header(reporter), json=ANSWERS
    )

    assert response.status_code == 400


async def test_another_citizen_cannot_read_a_survey(async_client, async_session):
    """Any citizen could read any other citizen's rating and free-text feedback."""
    reporter = await make_async_user(async_session)
    neighbour = await make_async_user(async_session)
    issue = await make_async_issue(async_session, reporter, status="resolved")
    await _survey(async_session, issue, reporter, feedback="the worker was rude")

    as_neighbour = await async_client.get(
        f"/issues/{issue.id}/survey", headers=auth_header(neighbour)
    )
    as_reporter = await async_client.get(
        f"/api/v1/issues/{issue.id}/survey", headers=auth_header(reporter)
    )

    assert as_neighbour.status_code == 404
    assert "rude" not in as_neighbour.text
    assert as_reporter.status_code == 200


async def test_admin_survey_stats_are_scoped_and_never_name_the_citizen(
    async_client, async_session, async_hierarchy
):
    ward_admin = await make_async_user(
        async_session, UserRole.WARD_ADMIN, ward_id=async_hierarchy["ward"].id
    )
    reporter = await make_async_user(async_session)
    inside = await make_async_issue(
        async_session, reporter, status="resolved", ward_id=async_hierarchy["ward"].id
    )
    outside = await make_async_issue(
        async_session, reporter, status="resolved", ward_id=async_hierarchy["other_ward"].id
    )
    await _survey(async_session, inside, reporter)
    await _survey(async_session, outside, reporter)

    stats = await async_client.get("/api/v1/admin/surveys/stats", headers=auth_header(ward_admin))
    listed = await async_client.get(
        "/api/v1/admin/surveys", headers=auth_header(ward_admin), params={"size": 10}
    )
    legacy = await async_client.get("/admin/surveys/stats", headers=auth_header(ward_admin))

    assert stats.json()["data"]["total_responses"] == 1
    assert stats.json()["data"]["speed_breakdown"] == {"1": 0, "2": 0, "3": 1}
    assert listed.json()["data"]["total"] == 1
    assert str(reporter.id) not in listed.text
    assert legacy.status_code == 200, legacy.text
    assert len(legacy.json()["all_surveys"]) == 1
    assert str(reporter.id) not in legacy.text


async def test_admin_survey_list_filters_on_the_server(async_client, async_session):
    """The console filtered the full list in the browser; with paging it asks the server."""
    super_admin = await make_async_user(async_session, UserRole.ADMIN)
    reporter = await make_async_user(async_session)
    fast = await make_async_issue(async_session, reporter, status="resolved")
    slow = await make_async_issue(async_session, reporter, status="resolved")
    await _survey(async_session, fast, reporter, feedback="quick crew")
    slow_survey = await _survey(async_session, slow, reporter, feedback="took weeks")
    slow_survey.speed_rating = 1
    slow_survey.fully_resolved = False
    await async_session.flush()

    by_speed = await async_client.get(
        "/api/v1/admin/surveys", headers=auth_header(super_admin), params={"speed_rating": 1}
    )
    by_text = await async_client.get(
        "/api/v1/admin/surveys", headers=auth_header(super_admin), params={"q": "QUICK"}
    )
    by_resolution = await async_client.get(
        "/api/v1/admin/surveys",
        headers=auth_header(super_admin),
        params={"fully_resolved": "false"},
    )

    assert [item["issue_id"] for item in by_speed.json()["data"]["items"]] == [str(slow.id)]
    assert [item["issue_id"] for item in by_text.json()["data"]["items"]] == [str(fast.id)]
    assert [item["issue_id"] for item in by_resolution.json()["data"]["items"]] == [str(slow.id)]

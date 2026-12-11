"""Reading issues: /api/v1/issues and the legacy adapters over the same service.

Includes the read-scope and reporter-privacy tests that moved here from
test_issue_read_scope, test_list_endpoint_errors and test_reporter_privacy when
these routes moved onto the async session.
"""

from datetime import datetime, timedelta

import pytest
import pytest_asyncio

from app.constants.enums import UserRole
from app.core.time import now_utc
from app.services.ward_health_service import WardStats, calculate_ward_health
from tests.conftest import auth_header
from tests.support.async_db import make_async_issue, make_async_user

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio

REPORTER_PHONE = "+919812345678"


@pytest_asyncio.fixture
async def people(async_session, async_hierarchy):
    return {
        "citizen": await make_async_user(async_session),
        "other_citizen": await make_async_user(async_session),
        "worker": await make_async_user(async_session, UserRole.WORKER),
        "ward_admin": await make_async_user(
            async_session, UserRole.WARD_ADMIN, ward_id=async_hierarchy["ward"].id
        ),
        "super_admin": await make_async_user(async_session, UserRole.ADMIN),
    }


def descriptions(items) -> set[str]:
    return {item["description"] for item in items}


# ── Lists and scope ───────────────────────────────────────────────────────────


async def test_issue_list_returns_only_the_ward_for_a_ward_admin(
    async_client, async_session, async_hierarchy, people
):
    """GET /issues applied no admin scope: a ward admin listed every issue in the state."""
    await make_async_issue(
        async_session, people["citizen"], ward_id=async_hierarchy["ward"].id, description="in ward"
    )
    await make_async_issue(
        async_session,
        people["citizen"],
        ward_id=async_hierarchy["other_ward"].id,
        description="other ward",
    )

    versioned = await async_client.get("/api/v1/issues", headers=auth_header(people["ward_admin"]))

    assert descriptions(versioned.json()["data"]["items"]) == {"in ward"}
    assert versioned.json()["data"]["total"] == 1


async def test_issue_list_filters_urgent_priority(async_client, async_session, people):
    """The filter accepted "critical", which is not a priority, so urgent issues could not be filtered."""
    await make_async_issue(
        async_session, people["citizen"], priority="urgent", description="urgent one"
    )
    await make_async_issue(async_session, people["citizen"], priority="low", description="low one")

    versioned = await async_client.get(
        "/api/v1/issues", params={"priority": "urgent"}, headers=auth_header(people["citizen"])
    )

    assert descriptions(versioned.json()["data"]["items"]) == {"urgent one"}


async def test_issue_list_returns_422_for_unknown_status(async_client, people):
    versioned = await async_client.get(
        "/api/v1/issues", params={"status": "escalated"}, headers=auth_header(people["citizen"])
    )

    assert versioned.status_code == 422


async def test_following_lists_upvoted_issues_of_others(async_client, async_session, people):
    from app.models.issue_vote_model import IssueVote

    followed = await make_async_issue(
        async_session, people["other_citizen"], description="followed"
    )
    await make_async_issue(async_session, people["other_citizen"], description="not followed")
    async_session.add(IssueVote(issue_id=followed.id, user_id=people["citizen"].id))
    await async_session.flush()

    response = await async_client.get(
        "/api/v1/issues/following", headers=auth_header(people["citizen"])
    )

    items = response.json()["data"]["items"]
    assert descriptions(items) == {"followed"}
    assert items[0]["user_upvoted"] is True


# ── Search (moved from test_list_endpoint_errors) ─────────────────────────────


async def test_issue_search_returns_only_own_issues_for_citizen(
    async_client, async_session, people
):
    await make_async_issue(async_session, people["citizen"], description="mine: blocked drain")
    await make_async_issue(
        async_session, people["other_citizen"], description="theirs: blocked drain"
    )

    response = await async_client.get(
        "/api/v1/issues/search", params={"q": "drain"}, headers=auth_header(people["citizen"])
    )

    assert response.status_code == 200
    assert descriptions(response.json()["data"]["items"]) == {"mine: blocked drain"}


async def test_issue_search_excludes_other_wards_for_ward_admin(
    async_client, async_session, async_hierarchy, people
):
    await make_async_issue(
        async_session,
        people["citizen"],
        ward_id=async_hierarchy["ward"].id,
        description="in scope drain",
    )
    await make_async_issue(
        async_session,
        people["citizen"],
        ward_id=async_hierarchy["other_ward"].id,
        description="out of scope drain",
    )

    response = await async_client.get(
        "/api/v1/issues/search", params={"q": "drain"}, headers=auth_header(people["ward_admin"])
    )

    assert descriptions(response.json()["data"]["items"]) == {"in scope drain"}


async def test_issue_search_returns_nothing_for_ward_admin_without_a_ward(
    async_client, async_session, people
):
    """Scope fails closed: an admin whose ward was never set sees nothing, not everything."""
    unscoped_admin = await make_async_user(async_session, UserRole.WARD_ADMIN)
    await make_async_issue(async_session, people["citizen"], description="any drain")

    response = await async_client.get(
        "/api/v1/issues/search", params={"q": "drain"}, headers=auth_header(unscoped_admin)
    )

    assert response.status_code == 200
    assert response.json()["data"]["items"] == []


async def test_issue_search_sees_every_ward_for_super_admin(
    async_client, async_session, async_hierarchy, people
):
    for ward_key, text in (("ward", "first drain"), ("other_ward", "second drain")):
        await make_async_issue(
            async_session, people["citizen"], ward_id=async_hierarchy[ward_key].id, description=text
        )

    response = await async_client.get(
        "/api/v1/issues/search", params={"q": "drain"}, headers=auth_header(people["super_admin"])
    )

    assert descriptions(response.json()["data"]["items"]) == {"first drain", "second drain"}


async def test_issue_search_returns_422_for_unknown_status(async_client, people):
    response = await async_client.get(
        "/api/v1/issues/search",
        params={"q": "drain", "status": "escalated"},
        headers=auth_header(people["citizen"]),
    )

    assert response.status_code == 422


# ── One issue and its timeline (moved from test_issue_read_scope) ─────────────


@pytest_asyncio.fixture
async def out_of_scope_issue(async_session, async_hierarchy, people):
    return await make_async_issue(
        async_session,
        people["citizen"],
        ward_id=async_hierarchy["other_ward"].id,
        description="secret other ward",
    )


async def test_issue_read_returns_404_for_out_of_scope_admin(
    async_client, people, out_of_scope_issue
):
    for path in (
        f"/api/v1/issues/{out_of_scope_issue.id}",
        f"/api/v1/issues/{out_of_scope_issue.id}",
    ):
        response = await async_client.get(path, headers=auth_header(people["ward_admin"]))
        assert response.status_code == 404


async def test_issue_read_returns_200_for_citizen_on_any_issue(
    async_client, people, out_of_scope_issue
):
    response = await async_client.get(
        f"/api/v1/issues/{out_of_scope_issue.id}", headers=auth_header(people["other_citizen"])
    )

    assert response.status_code == 200


async def test_issue_timeline_returns_404_for_out_of_scope_admin(
    async_client, people, out_of_scope_issue
):
    response = await async_client.get(
        f"/api/v1/issues/{out_of_scope_issue.id}/timeline",
        headers=auth_header(people["ward_admin"]),
    )

    assert response.status_code == 404


async def test_issue_timeline_returns_403_for_unassigned_worker(
    async_client, people, out_of_scope_issue
):
    response = await async_client.get(
        f"/api/v1/issues/{out_of_scope_issue.id}/timeline", headers=auth_header(people["worker"])
    )

    assert response.status_code == 403


async def test_issue_timeline_returns_404_for_deleted_issue(async_client, async_session, people):
    deleted = await make_async_issue(async_session, people["citizen"], is_deleted=True)

    response = await async_client.get(
        f"/api/v1/issues/{deleted.id}/timeline", headers=auth_header(people["citizen"])
    )

    assert response.status_code == 404


async def test_issue_timeline_lists_steps_oldest_first_for_in_scope_admin(
    async_client, async_session, async_hierarchy, people
):
    issue = await make_async_issue(
        async_session,
        people["citizen"],
        ward_id=async_hierarchy["ward"].id,
        status="resolved",
        resolved_at=now_utc() + timedelta(hours=1),
    )

    response = await async_client.get(
        f"/api/v1/issues/{issue.id}/timeline", headers=auth_header(people["ward_admin"])
    )

    assert response.status_code == 200
    events = [step["event"] for step in response.json()["data"]]
    assert events[0] == "reported"
    assert events[-1] == "resolved"


async def test_issue_timeline_shows_each_step_at_its_own_time_when_resolved(
    async_client, async_session, people
):
    """Assigned, started and blocked all showed the resolution time (updated_at)."""
    reported = now_utc() - timedelta(hours=10)
    step = {
        name: reported + timedelta(hours=hours)
        for name, hours in (
            ("assigned", 1),
            ("started", 2),
            ("blocked", 3),
            ("unblocked", 4),
            ("resolved", 5),
        )
    }
    issue = await make_async_issue(
        async_session,
        people["citizen"],
        created_at=reported,
        status="resolved",
        assigned_worker_id=people["worker"].id,
        started_at=step["started"],
        blocked_at=step["blocked"],
        blocked_reason="Crane needed",
        unblocked_at=step["unblocked"],
        resolved_at=step["resolved"],
    )
    # The listener stamps assigned_at when the worker is set; pin it for the test.
    issue.assigned_at = step["assigned"]
    await async_session.flush()

    response = await async_client.get(
        f"/api/v1/issues/{issue.id}/timeline", headers=auth_header(people["super_admin"])
    )

    assert response.status_code == 200, response.text
    timeline = {
        item["event"]: datetime.fromisoformat(item["at"]) for item in response.json()["data"]
    }
    assert list(timeline) == [
        "reported",
        "assigned",
        "in_progress",
        "blocked",
        "unblocked",
        "resolved",
    ]
    assert timeline["assigned"] == step["assigned"]
    assert timeline["in_progress"] == step["started"]
    assert timeline["blocked"] == step["blocked"]
    assert timeline["unblocked"] == step["unblocked"]


# ── Reporter privacy (moved from test_reporter_privacy) ───────────────────────


async def test_nearby_does_not_leak_reporter_phones(async_client, async_session, people):
    reporter = await make_async_user(async_session, phone=REPORTER_PHONE, name="Reporter Rita")
    await make_async_issue(async_session, reporter, latitude=23.02, longitude=72.57)

    versioned = await async_client.get(
        "/api/v1/issues/nearby",
        params={"latitude": 23.02, "longitude": 72.57, "radius_km": 5},
        headers=auth_header(people["other_citizen"]),
    )

    assert len(versioned.json()["data"]) == 1
    assert REPORTER_PHONE not in versioned.text


async def test_issue_detail_does_not_leak_reporter_phone(async_client, async_session, people):
    reporter = await make_async_user(async_session, phone=REPORTER_PHONE, name="Reporter Rita")
    issue = await make_async_issue(async_session, reporter)

    response = await async_client.get(
        f"/api/v1/issues/{issue.id}", headers=auth_header(people["other_citizen"])
    )

    assert response.status_code == 200, response.text
    assert REPORTER_PHONE not in response.text
    assert response.json()["data"]["reporter"]["name"] == "Reporter Rita"


async def test_nearby_leaves_out_issues_beyond_the_radius(async_client, async_session, people):
    await make_async_issue(
        async_session, people["citizen"], latitude=23.02, longitude=72.57, description="near"
    )
    await make_async_issue(
        async_session, people["citizen"], latitude=23.30, longitude=72.57, description="far"
    )

    response = await async_client.get(
        "/api/v1/issues/nearby",
        params={"latitude": 23.02, "longitude": 72.57, "radius_km": 2},
        headers=auth_header(people["citizen"]),
    )

    assert descriptions(response.json()["data"]) == {"near"}


# ── SLA ───────────────────────────────────────────────────────────────────────


async def test_sla_dashboard_counts_only_the_admins_ward(
    async_client, async_session, async_hierarchy, people
):
    """The dashboard counted every open issue in the state for any admin."""
    overdue = now_utc() - timedelta(hours=200)
    for ward in (async_hierarchy["ward"], async_hierarchy["other_ward"]):
        await make_async_issue(
            async_session, people["citizen"], ward_id=ward.id, created_at=overdue
        )
        await make_async_issue(
            async_session,
            people["citizen"],
            ward_id=ward.id,
            created_at=overdue,
            status="resolved",
            resolved_at=now_utc() - timedelta(hours=1),
        )

    response = await async_client.get(
        "/api/v1/issues/sla/dashboard", headers=auth_header(people["ward_admin"])
    )

    data = response.json()["data"]
    assert data["compliance_by_priority"]["medium"]["total"] == 1
    assert data["compliance_by_priority"]["medium"]["violated"] == 1
    assert data["open_overdue"] == 1


async def test_sla_dashboard_excludes_open_issue_from_compliance_when_nothing_resolved(
    async_client, async_session, people
):
    """One fresh open issue showed as "Medium 100% · 1/1" resolved within SLA."""
    await make_async_issue(async_session, people["citizen"], priority="medium")

    response = await async_client.get(
        "/api/v1/issues/sla/dashboard", headers=auth_header(people["super_admin"])
    )

    data = response.json()["data"]
    assert response.status_code == 200, response.text
    assert data["compliance_by_priority"] == {}
    assert (data["open_on_track"], data["open_overdue"]) == (1, 0)


async def test_sla_dashboard_measures_compliance_from_resolutions_when_resolved_on_time_or_late(
    async_client, async_session, people
):
    now = now_utc()
    # Urgent SLA is 24 hours: one fixed in 10 hours, one in 30 hours.
    for hours_taken in (10, 30):
        created_at = now - timedelta(hours=40)
        await make_async_issue(
            async_session,
            people["citizen"],
            priority="urgent",
            created_at=created_at,
            status="resolved",
            resolved_at=created_at + timedelta(hours=hours_taken),
        )
    # Resolved before the window: not counted.
    await make_async_issue(
        async_session,
        people["citizen"],
        priority="urgent",
        created_at=now - timedelta(days=60),
        status="resolved",
        resolved_at=now - timedelta(days=59),
    )

    response = await async_client.get(
        "/api/v1/issues/sla/dashboard", headers=auth_header(people["super_admin"])
    )

    urgent = response.json()["data"]["compliance_by_priority"]["urgent"]
    assert (urgent["total"], urgent["compliant"], urgent["violated"]) == (2, 1, 1)
    assert urgent["compliance_rate"] == 50.0


async def test_issue_sla_returns_404_for_out_of_scope_admin(
    async_client, people, out_of_scope_issue
):
    """The per-issue SLA view looked issues up with no scope check at all."""
    versioned = await async_client.get(
        f"/api/v1/issues/sla/{out_of_scope_issue.id}", headers=auth_header(people["ward_admin"])
    )

    assert versioned.status_code == 404


async def test_sla_dashboard_is_for_admins_only(async_client, people):
    response = await async_client.get(
        "/api/v1/issues/sla/dashboard", headers=auth_header(people["citizen"])
    )

    assert response.status_code == 403


# ── Ward health: one formula ──────────────────────────────────────────────────


async def test_ward_health_formula_weights_and_neutral_parts():
    nothing_resolved_all_overdue = calculate_ward_health(
        WardStats(
            total_issues=4,
            open_issues=4,
            resolved_issues=0,
            average_resolution_hours=None,
            average_rating=None,
            open_overdue_issues=4,
        )
    )
    slow_and_unhappy = calculate_ward_health(
        WardStats(
            total_issues=2,
            open_issues=0,
            resolved_issues=2,
            average_resolution_hours=168,
            average_rating=1,
        )
    )
    all_fast_and_happy = calculate_ward_health(
        WardStats(
            total_issues=2,
            open_issues=0,
            resolved_issues=2,
            average_resolution_hours=10,
            average_rating=5,
        )
    )
    empty = calculate_ward_health(
        WardStats(
            total_issues=0,
            open_issues=0,
            resolved_issues=0,
            average_resolution_hours=None,
            average_rating=None,
        )
    )

    # Only handling has data: 100 * (1 - 4 / (4 + 3)).
    assert nothing_resolved_all_overdue.score == 42.9
    # Handling 100 at 50%, speed 0 and rating 0 at 25% each.
    assert slow_and_unhappy.score == 50.0
    assert all_fast_and_happy.score == 100.0
    assert empty.score == 100.0


async def test_ward_health_stays_good_when_one_fresh_report_is_open():
    """One report filed five minutes ago turned a ward from 100 to 30, "Needs attention"."""
    health = calculate_ward_health(
        WardStats(
            total_issues=1,
            open_issues=1,
            resolved_issues=0,
            average_resolution_hours=None,
            average_rating=None,
            open_overdue_issues=0,
        )
    )

    assert health.score == 97.5
    assert health.score >= 80  # "Good" on the citizen home card


async def test_ward_health_drops_to_red_when_many_overdue_issues_are_open():
    one_overdue = calculate_ward_health(
        WardStats(
            total_issues=1,
            open_issues=1,
            resolved_issues=0,
            average_resolution_hours=None,
            average_rating=None,
            open_overdue_issues=1,
        )
    )
    ten_overdue = calculate_ward_health(
        WardStats(
            total_issues=10,
            open_issues=10,
            resolved_issues=0,
            average_resolution_hours=None,
            average_rating=None,
            open_overdue_issues=10,
        )
    )

    assert one_overdue.score == 75.0
    assert ten_overdue.score < 50  # "Needs attention"


async def test_ward_health_endpoint_counts_overdue_open_issues_when_past_sla(
    async_client, async_session, people
):
    # Medium SLA is 72 hours.
    await make_async_issue(
        async_session,
        people["citizen"],
        ward="Overdue Ward",
        created_at=now_utc() - timedelta(hours=80),
    )
    await make_async_issue(
        async_session, people["citizen"], ward="Overdue Ward", created_at=now_utc()
    )

    response = await async_client.get(
        "/api/v1/issues/ward-health",
        params={"ward": "Overdue Ward"},
        headers=auth_header(people["citizen"]),
    )

    data = response.json()["data"]
    assert response.status_code == 200, response.text
    assert (data["open_issues"], data["open_overdue_issues"]) == (2, 1)


async def test_ward_health_endpoint_uses_the_shared_formula(async_client, async_session, people):
    """The banner and the leaderboard used two formulas; both now call calculate_ward_health."""
    for hours, rating in ((30, 4), (80, 3), (None, None)):
        await make_async_issue(
            async_session,
            people["citizen"],
            ward="Score Ward",
            status="resolved" if hours else "open",
            created_at=now_utc() - timedelta(hours=100),
            resolved_at=(now_utc() - timedelta(hours=100 - hours)) if hours else None,
            citizen_rating=rating,
        )

    health = await async_client.get(
        "/api/v1/issues/ward-health",
        params={"ward": "Score Ward"},
        headers=auth_header(people["citizen"]),
    )

    assert health.status_code == 200
    stats = WardStats(
        total_issues=3,
        open_issues=1,
        resolved_issues=2,
        average_resolution_hours=55.0,
        average_rating=3.5,
        open_overdue_issues=1,
    )
    assert health.json()["data"]["score"] == calculate_ward_health(stats).score


async def test_issue_never_shows_a_nameless_workers_phone_number(async_client, async_session):
    """`assigned_worker_name` fell back to the phone number, which any citizen can read."""
    reporter = await make_async_user(async_session)
    reader = await make_async_user(async_session)
    worker = await make_async_user(async_session, UserRole.WORKER, name=None, phone="+919876501234")
    issue = await make_async_issue(async_session, reporter, assigned_worker_id=worker.id)

    response = await async_client.get(f"/api/v1/issues/{issue.id}", headers=auth_header(reader))

    assert response.status_code == 200, response.text
    assert "9876501234" not in response.text
    assert response.json()["data"]["assigned_worker_name"] == "Assigned worker"


async def test_nearby_returns_at_most_the_closest_issues_nearest_first(
    async_client, async_session, people
):
    """The nearby list had no limit: a busy area sent every issue within 20 km in one response."""
    from app.constants.issues import NEARBY_MAX_RESULTS

    for index in range(NEARBY_MAX_RESULTS + 5):
        await make_async_issue(
            async_session,
            people["citizen"],
            latitude=23.02 + 0.00005 * index,
            longitude=72.57,
            description=f"issue {index}",
        )

    response = await async_client.get(
        "/api/v1/issues/nearby",
        params={"latitude": 23.02, "longitude": 72.57, "radius_km": 5},
        headers=auth_header(people["citizen"]),
    )

    items = response.json()["data"]
    assert len(items) == NEARBY_MAX_RESULTS
    assert items[0]["description"] == "issue 0"


async def test_sla_dashboard_lists_are_capped_but_counts_stay_exact(
    async_client, async_session, people
):
    from app.constants.issues import SLA_DASHBOARD_MAX_LISTED

    overdue = now_utc() - timedelta(hours=300)
    for _ in range(SLA_DASHBOARD_MAX_LISTED + 5):
        await make_async_issue(
            async_session, people["citizen"], created_at=overdue, is_escalated=True
        )

    response = await async_client.get(
        "/api/v1/issues/sla/dashboard", headers=auth_header(people["super_admin"])
    )

    data = response.json()["data"]
    assert data["escalated_count"] == SLA_DASHBOARD_MAX_LISTED + 5
    assert len(data["escalated_issues"]) == SLA_DASHBOARD_MAX_LISTED

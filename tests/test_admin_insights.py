"""The admin dashboard, charts and insights, and the ward digest and SLA-risk write-ups.

Every number is computed in SQL over the whole area and survives without AI: no key, a
failing provider or a switched-off feature gives a null text, never a 500. Ported from
the sync tests of /admin/insights, plus what this move fixed:
- the dashboard counted deleted issues, skipped closed ones in "resolved today", and
  counted online workers across the whole state;
- the charts grouped issues by UTC day and loaded every issue into Python;
- the written summary was cached per process; it is now in Redis, shared by every worker.
"""

import os
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from app.constants.enums import UserRole
from app.core.config import settings
from app.core.time import now_utc
from app.integrations.cache import redis_client
from app.services import admin_insight_service
from tests.conftest import auth_header
from tests.support.async_db import make_async_issue, make_async_user

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio

TEST_REDIS_URL = os.environ.get("TEST_REDIS_URL", "")


@pytest.fixture(autouse=True)
def no_shared_cache(monkeypatch):
    monkeypatch.setattr(settings, "REDIS_URL", None)
    redis_client.reset_clients()
    yield
    redis_client.reset_clients()


@pytest_asyncio.fixture
async def shared_cache(monkeypatch, no_shared_cache):
    if not TEST_REDIS_URL:
        pytest.skip("TEST_REDIS_URL is not set")
    monkeypatch.setattr(settings, "REDIS_URL", TEST_REDIS_URL)
    redis_client.reset_clients()
    client = redis_client._get_async_client()
    await client.flushdb()
    yield
    await client.flushdb()


@pytest.fixture
def summary(monkeypatch):
    """A provider key, and a summary that answers with whatever the test sets."""
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "test-key")
    write = AsyncMock(return_value="Pothole reports doubled.")
    monkeypatch.setattr("app.services.insight_ai_service.summarise_insights", write)
    return write


def _aged(days):
    return now_utc() - timedelta(days=days)


async def _insights(async_client, user, **params):
    params.setdefault("narrative", "false")
    response = await async_client.get(
        "/api/v1/admin/insights", params=params, headers=auth_header(user)
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


@pytest_asyncio.fixture
async def people(async_session, async_hierarchy):
    return dict(
        citizen=await make_async_user(async_session),
        super_admin=await make_async_user(async_session, UserRole.ADMIN),
        ward_admin=await make_async_user(
            async_session, UserRole.WARD_ADMIN, ward_id=async_hierarchy["ward"].id
        ),
        other_ward_admin=await make_async_user(
            async_session, UserRole.WARD_ADMIN, ward_id=async_hierarchy["other_ward"].id
        ),
    )


async def _issue(async_session, people, **fields):
    return await make_async_issue(async_session, people["citizen"], **fields)


# ── AI quality ────────────────────────────────────────────────────────────────


async def test_ai_quality_counts_the_whole_dataset(async_client, async_session, people):
    for fields in (
        {"ai_confidence": 0.95},
        {"ai_confidence": 0.42},
        {"ai_confidence": 0.55},
        {"ai_resolution_quality": "poor"},
        {},
        {"ai_confidence": 0.1, "is_deleted": True},
    ):
        await _issue(async_session, people, **fields)

    ai = (await _insights(async_client, people["super_admin"]))["ai_quality"]

    assert (ai["total_issues"], ai["analysed"], ai["low_confidence"], ai["poor_resolutions"]) == (
        5,
        4,
        2,
        1,
    )
    assert ai["avg_confidence"] == round((0.95 + 0.42 + 0.55) / 3, 3)


async def test_insights_are_scoped(async_client, async_session, people, async_hierarchy):
    await _issue(async_session, people, ward_id=async_hierarchy["ward"].id, ai_confidence=0.1)
    await _issue(async_session, people, ward_id=async_hierarchy["other_ward"].id, ai_confidence=0.1)

    mine = await _insights(async_client, people["ward_admin"])
    theirs = await _insights(async_client, people["other_ward_admin"])

    assert mine["ai_quality"]["low_confidence"] == theirs["ai_quality"]["low_confidence"] == 1


# ── Movement and throughput ───────────────────────────────────────────────────


async def test_movement_is_guarded_by_percentage_and_base(async_client, async_session, people):
    for days_ago, issue_type, count in (
        (3, "pothole", 10),
        (40, "pothole", 4),
        (40, "garbage", 1),
        (3, "garbage", 3),
        (40, "streetlight", 10),
        (3, "streetlight", 20),
        (3, "drain", 5),
        (40, "sewage", 8),
    ):
        for _ in range(count):
            await _issue(async_session, people, issue_type=issue_type, created_at=_aged(days_ago))

    movement = {
        item["issue_type"]: item
        for item in (await _insights(async_client, people["super_admin"], days=30))["movement"]
    }

    assert (movement["pothole"]["delta"], movement["pothole"]["change_pct"]) == (6, 150.0)
    assert movement["garbage"]["notable"] is False, "1 -> 3 is not a surge"
    assert movement["streetlight"]["notable"] is True
    assert movement["drain"]["change_pct"] is None, "no baseline means no percentage"
    assert (movement["sewage"]["current"], movement["sewage"]["change_pct"]) == (0, -100.0)


async def test_backlog_ratio(async_client, async_session, people):
    for _ in range(6):
        await _issue(async_session, people, created_at=_aged(3))
    for _ in range(2):
        await _issue(
            async_session, people, created_at=_aged(3), status="closed", resolved_at=_aged(2)
        )

    throughput = (await _insights(async_client, people["super_admin"], days=30))["throughput"]

    assert (throughput["opened"], throughput["resolved"], throughput["backlog_ratio"]) == (
        8,
        2,
        4.0,
    )


async def test_backlog_ratio_is_null_when_nothing_was_resolved(async_client, async_session, people):
    await _issue(async_session, people, created_at=_aged(3))

    throughput = (await _insights(async_client, people["super_admin"]))["throughput"]

    assert throughput["backlog_ratio"] is None


# ── The narrative degrades, it does not break ─────────────────────────────────


async def test_no_provider_key_yields_a_null_narrative_and_full_numbers(
    async_client, async_session, people, monkeypatch
):
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "")
    await _issue(async_session, people, ai_confidence=0.2)

    body = await _insights(async_client, people["super_admin"], narrative="true")

    assert body["narrative"] is None
    assert body["ai_quality"]["low_confidence"] == 1


async def test_a_failing_provider_does_not_fail_the_request(
    async_client, async_session, people, summary
):
    summary.side_effect = RuntimeError("provider down")
    await _issue(async_session, people, ai_confidence=0.2)

    response = await async_client.get(
        "/api/v1/admin/insights",
        params={"narrative": "true"},
        headers=auth_header(people["super_admin"]),
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"]["narrative"] is None
    assert response.json()["data"]["ai_quality"]["low_confidence"] == 1


async def test_the_narrative_is_returned_and_dated(async_client, async_session, people, summary):
    body = await _insights(async_client, people["super_admin"], narrative="true")

    assert body["narrative"] == "Pothole reports doubled."
    assert body["narrative_generated_at"] is not None


async def test_insights_hold_no_open_transaction_when_the_model_is_called(
    async_client, async_session, people, summary
):
    open_during_call: list[bool] = []

    async def write(*_args, **_kwargs):
        open_during_call.append(async_session.in_transaction())
        return "Pothole reports doubled."

    summary.side_effect = write
    await _issue(async_session, people, ai_confidence=0.2)

    body = await _insights(async_client, people["super_admin"], narrative="true")

    assert body["narrative"] == "Pothole reports doubled."
    assert open_during_call == [False]


async def test_ward_digest_holds_no_open_transaction_when_the_model_is_called(
    async_client, async_session, people, async_hierarchy, monkeypatch
):
    ward = async_hierarchy["ward"]
    open_during_call: list[bool] = []

    async def write(*_args, **_kwargs):
        open_during_call.append(async_session.in_transaction())
        return "A quiet week."

    monkeypatch.setattr(settings, "AI_WARD_DIGEST_ENABLED", True)
    monkeypatch.setattr(admin_insight_service, "_write", write)

    response = await async_client.get(
        "/api/v1/admin/insights/ward-digest",
        params={"ward_id": str(ward.id)},
        headers=auth_header(people["ward_admin"]),
    )

    assert response.status_code == 200, response.text
    assert open_during_call == [False]


async def test_narrative_false_skips_the_provider(async_client, async_session, people, summary):
    body = await _insights(async_client, people["super_admin"], narrative="false")

    summary.assert_not_awaited()
    assert body["narrative"] is None


async def test_the_narrative_is_cached_per_area_and_period(
    async_client, async_session, people, summary, shared_cache
):
    first = await _insights(async_client, people["super_admin"], narrative="true")
    second = await _insights(async_client, people["super_admin"], narrative="true")
    other_period = await _insights(async_client, people["super_admin"], narrative="true", days=7)

    assert summary.await_count == 2, "the repeat is cached; another period is not"
    assert second["narrative_generated_at"] == first["narrative_generated_at"]
    assert other_period["narrative"] == "Pothole reports doubled."


async def test_only_aggregates_are_sent_to_the_model(async_client, async_session, people, summary):
    await _issue(
        async_session,
        people,
        description="Ravi Patel, flat 12B, mobile 9876543210",
        address="12B Nehru Road",
        ai_confidence=0.2,
    )

    await _insights(async_client, people["super_admin"], narrative="true")

    sent = str(summary.await_args.args)
    assert "Ravi Patel" not in sent and "9876543210" not in sent and "Nehru Road" not in sent


async def test_a_citizen_cannot_read_insights(async_client, people):
    response = await async_client.get(
        "/api/v1/admin/insights", headers=auth_header(people["citizen"])
    )

    assert response.status_code == 403


# ── Dashboard and charts ──────────────────────────────────────────────────────


async def test_dashboard_skips_deleted_issues_counts_closed_and_scopes_workers(
    async_client, async_session, people, async_hierarchy
):
    ward, other_ward = async_hierarchy["ward"], async_hierarchy["other_ward"]
    await _issue(async_session, people, ward_id=ward.id)
    await _issue(async_session, people, ward_id=ward.id, is_deleted=True)
    await _issue(async_session, people, ward_id=ward.id, status="closed", resolved_at=now_utc())
    await make_async_user(async_session, UserRole.WORKER, ward_id=ward.id, is_online=True)
    await make_async_user(async_session, UserRole.WORKER, ward_id=other_ward.id, is_online=True)

    response = await async_client.get(
        "/api/v1/admin/dashboard", headers=auth_header(people["ward_admin"])
    )

    dashboard = response.json()["data"]
    assert (dashboard["total_issues"], dashboard["total_open"]) == (2, 1)
    assert dashboard["total_resolved_today"] == 1
    assert dashboard["total_workers_online"] == 1


async def test_analytics_groups_by_local_day(async_client, async_session, people):
    for _ in range(2):
        await _issue(async_session, people, issue_type="pothole", ward="Ward A")
    await _issue(async_session, people, issue_type="drain", ward="Ward B", priority="high")

    current = await async_client.get(
        "/api/v1/admin/analytics", headers=auth_header(people["super_admin"])
    )

    body = current.json()["data"]
    assert body["total_in_period"] == 3
    assert body["by_type"] == {"pothole": 2, "drain": 1}
    assert body["top_wards"][0] == {"key": "Ward A", "count": 2}
    assert sum(body["daily_counts"].values()) == 3


# ── Ward digest ───────────────────────────────────────────────────────────────


async def test_ward_digest_counts_the_week_and_writes_it_up(
    async_client, async_session, people, async_hierarchy, monkeypatch
):
    ward = async_hierarchy["ward"]
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "test-key")
    write = AsyncMock(return_value="A quiet week in Test Ward.")
    monkeypatch.setattr(admin_insight_service, "_write", write)
    await _issue(async_session, people, ward_id=ward.id, created_at=_aged(2))
    await _issue(async_session, people, ward_id=ward.id, created_at=_aged(10))
    await _issue(
        async_session,
        people,
        ward_id=ward.id,
        created_at=_aged(3),
        status="resolved",
        resolved_at=_aged(1),
    )

    response = await async_client.get(
        "/api/v1/admin/insights/ward-digest",
        params={"ward_id": str(ward.id)},
        headers=auth_header(people["ward_admin"]),
    )

    digest = response.json()["data"]
    assert response.status_code == 200, response.text
    figures = digest["figures"]
    assert (figures["opened"], figures["opened_previous"], figures["resolved"]) == (2, 1, 1)
    assert figures["open_now"] == 2
    assert digest["summary"] == "A quiet week in Test Ward."


async def test_ward_digest_is_404_outside_the_area_and_textless_when_switched_off(
    async_client, async_session, people, async_hierarchy, monkeypatch
):
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(settings, "AI_WARD_DIGEST_ENABLED", False)
    write = AsyncMock(return_value="unused")
    monkeypatch.setattr(admin_insight_service, "_write", write)
    headers = auth_header(people["ward_admin"])

    elsewhere = await async_client.get(
        "/api/v1/admin/insights/ward-digest",
        params={"ward_id": str(async_hierarchy["other_ward"].id)},
        headers=headers,
    )
    own = await async_client.get(
        "/api/v1/admin/insights/ward-digest",
        params={"ward_id": str(async_hierarchy["ward"].id)},
        headers=headers,
    )

    assert elsewhere.status_code == 404
    assert own.json()["data"]["summary"] is None
    write.assert_not_awaited()


# ── SLA risks ─────────────────────────────────────────────────────────────────


async def test_sla_risks_rank_by_time_left_and_name_the_risk(
    async_client, async_session, people, async_hierarchy, monkeypatch
):
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "test-key")
    write = AsyncMock(return_value="Assign a worker to the urgent pothole first.")
    monkeypatch.setattr(admin_insight_service, "_write", write)
    worker = await make_async_user(async_session, UserRole.WORKER)
    late = await _issue(async_session, people, priority="urgent", created_at=_aged(2))
    soon = await _issue(
        async_session,
        people,
        priority="urgent",
        created_at=now_utc() - timedelta(hours=20),
        assigned_worker_id=worker.id,
        status="assigned",
        is_blocked=True,
    )
    await _issue(async_session, people, priority="low", created_at=_aged(1))
    await _issue(async_session, people, priority="urgent", created_at=_aged(5), is_escalated=True)

    response = await async_client.get(
        "/api/v1/admin/insights/sla-risks", headers=auth_header(people["super_admin"])
    )

    risks = response.json()["data"]
    assert response.status_code == 200, response.text
    assert [item["issue_id"] for item in risks["items"][:2]] == [str(late.id), str(soon.id)]
    assert risks["items"][0]["hours_remaining"] < 0
    assert risks["items"][0]["is_unassigned"] is True
    assert (risks["items"][1]["is_blocked"], risks["items"][1]["worker_open_tasks"]) == (True, 1)
    assert len(risks["items"]) == 3, "an escalated issue is already with the admins"
    assert risks["explanation"] == "Assign a worker to the urgent pothole first."
    sent = str(write.await_args.args)
    assert "description" not in sent and people["citizen"].phone not in sent

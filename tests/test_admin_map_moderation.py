"""Flags, the heatmap, the time machine and the SOS banner, on /api/v1/admin and legacy paths.

Before this:
- the SOS banner answered 500 whenever an SOS issue was active;
- an unknown flag status and a malformed time-machine date answered 500;
- the heatmap and the time machine loaded every matching issue, with no limit.

The time machine's interval bound is ported from test_phase9_performance.py.
"""

from datetime import UTC, date, datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.constants.enums import FlagStatus, IssueStatus, UserRole
from app.models.issue_flag_model import IssueFlag
from tests.conftest import auth_header
from tests.support.async_db import make_async_issue, make_async_user

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio

ADMIN = "/api/v1/admin"


@pytest_asyncio.fixture
async def people(async_session, async_hierarchy):
    place = async_hierarchy
    return dict(
        place=place,
        ward_admin=await make_async_user(
            async_session, UserRole.WARD_ADMIN, ward_id=place["ward"].id
        ),
        super_admin=await make_async_user(async_session, UserRole.ADMIN),
        citizen=await make_async_user(async_session),
    )


async def _issue(async_session, people, ward_key="ward", **fields):
    return await make_async_issue(
        async_session, people["citizen"], ward_id=people["place"][ward_key].id, **fields
    )


async def _flag(async_session, people, issue, **fields):
    defaults = dict(reporter_id=people["citizen"].id, issue_id=issue.id, reason="spam")
    defaults.update(fields)
    flag = IssueFlag(**defaults)
    async_session.add(flag)
    await async_session.flush()
    return flag


# ── Flags ─────────────────────────────────────────────────────────────────────


async def test_flag_list_shows_only_flags_on_live_issues_in_the_area(
    async_client, async_session, people
):
    mine = await _flag(async_session, people, await _issue(async_session, people))
    await _flag(async_session, people, await _issue(async_session, people, ward_key="other_ward"))
    await _flag(async_session, people, await _issue(async_session, people, is_deleted=True))

    response = await async_client.get(f"{ADMIN}/flags", headers=auth_header(people["ward_admin"]))

    assert response.status_code == 200, response.text
    page = response.json()["data"]
    assert [item["id"] for item in page["items"]] == [str(mine.id)]
    assert page["total"] == 1


async def test_flag_list_filters_by_status(async_client, async_session, people):
    issue = await _issue(async_session, people)
    await _flag(async_session, people, issue)
    reviewed = await _flag(
        async_session,
        people,
        issue,
        status=FlagStatus.REVIEWED,
        reporter_id=(await make_async_user(async_session)).id,
    )

    response = await async_client.get(
        f"{ADMIN}/flags", headers=auth_header(people["ward_admin"]), params={"status": "reviewed"}
    )

    assert [item["id"] for item in response.json()["data"]["items"]] == [str(reviewed.id)]


@pytest.mark.parametrize("path", [f"{ADMIN}/flags", "/admin/flags"])
async def test_flag_list_returns_422_for_an_unknown_status(async_client, people, path):
    response = await async_client.get(
        path, headers=auth_header(people["ward_admin"]), params={"status": "spam"}
    )

    assert response.status_code == 422, response.text


async def test_flag_review_marks_a_flag_in_the_area(async_client, async_session, people):
    flag = await _flag(async_session, people, await _issue(async_session, people))

    response = await async_client.patch(
        f"{ADMIN}/flags/{flag.id}",
        headers=auth_header(people["ward_admin"]),
        json={"status": "dismissed"},
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"]["status"] == "dismissed"
    stored = await async_session.scalar(
        select(IssueFlag.status)
        .where(IssueFlag.id == flag.id)
        .execution_options(populate_existing=True)
    )
    assert stored == FlagStatus.DISMISSED


async def test_flag_review_returns_404_outside_the_area(async_client, async_session, people):
    flag = await _flag(
        async_session, people, await _issue(async_session, people, ward_key="other_ward")
    )

    response = await async_client.patch(
        f"{ADMIN}/flags/{flag.id}",
        headers=auth_header(people["ward_admin"]),
        json={"status": "reviewed"},
    )

    assert response.status_code == 404, response.text


async def test_legacy_flag_paths_keep_their_old_shapes(async_client, async_session, people):
    flag = await _flag(async_session, people, await _issue(async_session, people))
    headers = auth_header(people["ward_admin"])

    listed = await async_client.get("/admin/flags", headers=headers)
    reviewed = await async_client.patch(
        f"/admin/flags/{flag.id}", headers=headers, params={"status": "reviewed"}
    )
    refused = await async_client.patch(
        f"/admin/flags/{flag.id}", headers=headers, params={"status": "pending"}
    )

    assert listed.json()["items"][0]["id"] == str(flag.id)
    assert listed.json()["total"] == 1
    assert reviewed.json()["status"] == "reviewed"
    assert refused.status_code == 400, refused.text


# ── Heatmap ───────────────────────────────────────────────────────────────────


async def test_heatmap_shows_unfinished_issues_in_the_area_weighted_by_severity(
    async_client, async_session, people
):
    high = await _issue(async_session, people, severity="high")
    await _issue(async_session, people, status=IssueStatus.RESOLVED)
    await _issue(async_session, people, ward_key="other_ward")

    response = await async_client.get(f"{ADMIN}/heatmap", headers=auth_header(people["ward_admin"]))

    assert response.status_code == 200, response.text
    heatmap = response.json()["data"]
    assert [(point["id"], point["weight"]) for point in heatmap["points"]] == [(str(high.id), 3)]
    assert heatmap["is_truncated"] is False


async def test_heatmap_is_capped_and_says_so(async_client, async_session, people, monkeypatch):
    from app.services import admin_map_service

    monkeypatch.setattr(admin_map_service, "HEATMAP_MAX_POINTS", 1)
    for _ in range(2):
        await _issue(async_session, people)

    response = await async_client.get(f"{ADMIN}/heatmap", headers=auth_header(people["ward_admin"]))
    legacy = await async_client.get("/admin/heatmap", headers=auth_header(people["ward_admin"]))

    assert len(response.json()["data"]["points"]) == 1
    assert response.json()["data"]["is_truncated"] is True
    assert len(legacy.json()) == 1
    assert {"lat", "lng", "weight", "ward_name"} <= legacy.json()[0].keys()


# ── Time machine ──────────────────────────────────────────────────────────────


async def test_time_machine_shows_issues_open_at_the_end_of_each_day(
    async_client, async_session, people
):
    day_one = date(2026, 11, 1)
    noon = datetime(2026, 11, 1, 12, tzinfo=UTC)
    fixed = await _issue(
        async_session,
        people,
        created_at=noon,
        status=IssueStatus.RESOLVED,
        resolved_at=noon + timedelta(days=1),
    )
    lasting = await _issue(async_session, people, created_at=noon + timedelta(days=1))
    await _issue(
        async_session,
        people,
        created_at=noon - timedelta(days=30),
        status=IssueStatus.RESOLVED,
        resolved_at=noon - timedelta(days=20),
    )

    response = await async_client.get(
        f"{ADMIN}/heatmap/time-machine",
        headers=auth_header(people["ward_admin"]),
        params={"start_date": day_one.isoformat(), "end_date": "2026-11-03"},
    )

    assert response.status_code == 200, response.text
    snapshots = response.json()["data"]["snapshots"]
    assert [snapshot["date"] for snapshot in snapshots] == [
        "2026-11-01",
        "2026-11-02",
        "2026-11-03",
    ]
    assert [{point["id"] for point in snapshot["points"]} for snapshot in snapshots] == [
        {str(fixed.id)},
        {str(lasting.id)},
        {str(lasting.id)},
    ]


@pytest.mark.parametrize(
    ("params", "status_code"),
    [
        ({"start_date": "2026-13-01", "end_date": "2026-12-02"}, 422),
        ({"start_date": "2026-01-01", "end_date": "2026-01-02", "interval_days": 0}, 422),
        ({"start_date": "2026-01-01", "end_date": "2026-06-01"}, 400),
        ({"start_date": "2026-02-01", "end_date": "2026-01-01"}, 400),
    ],
)
@pytest.mark.parametrize("path", [f"{ADMIN}/heatmap/time-machine", "/admin/heatmap/timemachine"])
async def test_time_machine_rejects_bad_ranges(async_client, people, path, params, status_code):
    response = await async_client.get(
        path, headers=auth_header(people["super_admin"]), params=params
    )

    assert response.status_code == status_code, response.text


async def test_legacy_time_machine_returns_the_bare_snapshots(async_client, async_session, people):
    await _issue(async_session, people)
    today = date.today().isoformat()

    response = await async_client.get(
        "/admin/heatmap/timemachine",
        headers=auth_header(people["ward_admin"]),
        params={"start_date": today, "end_date": today},
    )

    assert response.status_code == 200, response.text
    assert response.json()[0]["active_count"] == 1


# ── SOS ───────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("path", [f"{ADMIN}/sos", "/admin/sos/active"])
async def test_sos_lists_active_sos_issues_in_the_area(async_client, async_session, people, path):
    sos = await _issue(
        async_session, people, is_sos=True, created_at=datetime.now(UTC) - timedelta(minutes=12)
    )
    await _issue(async_session, people, is_sos=True, status=IssueStatus.RESOLVED)
    await _issue(async_session, people, is_sos=True, ward_key="other_ward")
    await _issue(async_session, people)

    response = await async_client.get(path, headers=auth_header(people["ward_admin"]))

    assert response.status_code == 200, response.text
    listed = response.json()["data"] if path.startswith(ADMIN) else response.json()
    assert [item["id"] for item in listed] == [str(sos.id)]
    assert listed[0]["minutes_ago"] == 12
    assert listed[0]["id_short"] == str(sos.id)[:8]

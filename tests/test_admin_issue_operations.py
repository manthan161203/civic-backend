"""Bulk actions, the auto-assign sweep, CSV export and squads, on /api/v1/admin and legacy paths.

Before this:
- a bulk action reached deleted issues, pulled resolved ones back to "assigned", took a
  worker from outside the admin's area and answered 500 for an unknown priority;
- the auto-assign sweep answered 500 on every call;
- a citizen's ``=HYPERLINK(...)`` description ran as a formula in the exported CSV;
- a squad stored any assistant ids unchecked, took a lead from anywhere and went onto
  resolved issues.

The squad reads are ported from test_issue_read_scope.py, the export's unknown status from
test_list_endpoint_errors.py.
"""

import uuid

import pytest
import pytest_asyncio
from sqlalchemy import func, select

from app.constants.enums import IssueStatus, UserRole
from app.models.issue_model import Issue
from app.models.issue_squad_model import IssueSquad
from app.models.notification_model import Notification
from tests.conftest import auth_header
from tests.support.async_db import make_async_issue, make_async_user

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio

ISSUES = "/api/v1/admin/issues"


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


async def _worker(async_session, people, ward_key="ward", **fields):
    defaults = dict(ward_id=people["place"][ward_key].id, is_online=True, is_available=True)
    defaults.update(fields)
    return await make_async_user(async_session, UserRole.WORKER, **defaults)


async def _fresh(async_session, issue_id):
    return await async_session.scalar(
        select(Issue).where(Issue.id == issue_id).execution_options(populate_existing=True)
    )


async def _bulk(async_client, admin, issues, action, **fields):
    return await async_client.post(
        f"{ISSUES}/bulk",
        headers=auth_header(admin),
        json={"issue_ids": [str(issue.id) for issue in issues], "action": action, **fields},
    )


# ── Bulk actions ──────────────────────────────────────────────────────────────


async def test_bulk_assign_gives_open_issues_to_the_worker_and_tells_them(
    async_client, async_session, people
):
    first = await _issue(async_session, people)
    second = await _issue(async_session, people)
    worker = await _worker(async_session, people)

    response = await _bulk(
        async_client,
        people["ward_admin"],
        [first, second],
        "assign",
        worker_id=str(worker.id),
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"] == {"processed": 2, "skipped": 0}
    for issue in (first, second):
        fresh = await _fresh(async_session, issue.id)
        assert (fresh.assigned_worker_id, fresh.status) == (worker.id, IssueStatus.ASSIGNED)
    told = await async_session.scalar(
        select(func.count()).select_from(Notification).where(Notification.user_id == worker.id)
    )
    assert told == 2


async def test_bulk_assign_returns_403_for_a_worker_outside_the_area(
    async_client, async_session, people
):
    issue = await _issue(async_session, people)
    outsider = await _worker(async_session, people, ward_key="other_ward")

    response = await _bulk(
        async_client, people["ward_admin"], [issue], "assign", worker_id=str(outsider.id)
    )

    assert response.status_code == 403, response.text
    assert (await _fresh(async_session, issue.id)).assigned_worker_id is None


async def test_bulk_assign_returns_400_for_an_offline_worker(async_client, async_session, people):
    issue = await _issue(async_session, people)
    offline = await _worker(async_session, people, is_online=False)

    response = await _bulk(
        async_client, people["ward_admin"], [issue], "assign", worker_id=str(offline.id)
    )

    assert response.status_code == 400, response.text


async def test_bulk_assign_skips_finished_deleted_refused_and_other_area_issues(
    async_client, async_session, people
):
    worker = await _worker(async_session, people)
    resolved = await _issue(async_session, people, status=IssueStatus.RESOLVED)
    deleted = await _issue(async_session, people, is_deleted=True)
    refused = await _issue(async_session, people, rejected_by_ids=[str(worker.id)])
    elsewhere = await _issue(async_session, people, ward_key="other_ward")

    response = await _bulk(
        async_client,
        people["ward_admin"],
        [resolved, deleted, refused, elsewhere],
        "assign",
        worker_id=str(worker.id),
    )

    assert response.json()["data"] == {"processed": 0, "skipped": 4}
    assert (await _fresh(async_session, resolved.id)).status == IssueStatus.RESOLVED
    assert (await _fresh(async_session, deleted.id)).assigned_worker_id is None


async def test_bulk_close_and_escalate_skip_issues_already_in_that_state(
    async_client, async_session, people
):
    closed = await _issue(async_session, people, status=IssueStatus.CLOSED, is_escalated=True)
    open_issue = await _issue(async_session, people)
    admin = people["ward_admin"]

    closing = await _bulk(async_client, admin, [closed, open_issue], "close")
    escalating = await _bulk(async_client, admin, [closed, open_issue], "escalate")

    assert closing.json()["data"] == {"processed": 1, "skipped": 1}
    assert escalating.json()["data"] == {"processed": 1, "skipped": 1}
    fresh = await _fresh(async_session, open_issue.id)
    assert (fresh.status, fresh.is_escalated) == (IssueStatus.CLOSED, True)
    assert fresh.escalated_at is not None


async def test_bulk_set_priority_changes_the_priority(async_client, async_session, people):
    issue = await _issue(async_session, people)

    response = await _bulk(
        async_client, people["ward_admin"], [issue], "set_priority", priority="urgent"
    )

    assert response.json()["data"]["processed"] == 1
    assert (await _fresh(async_session, issue.id)).priority == "urgent"


@pytest.mark.parametrize(
    "fields",
    [
        {"action": "set_priority", "priority": "whenever"},
        {"action": "set_priority"},
        {"action": "assign"},
        {"action": "delete"},
    ],
)
async def test_bulk_returns_422_for_a_bad_action_or_missing_value(
    async_client, async_session, people, fields
):
    issue = await _issue(async_session, people)

    response = await async_client.post(
        f"{ISSUES}/bulk",
        headers=auth_header(people["ward_admin"]),
        json={"issue_ids": [str(issue.id)], **fields},
    )

    assert response.status_code == 422, response.text


# ── Auto-assign sweep ─────────────────────────────────────────────────────────


async def test_auto_assign_sweep_counts_and_does_not_alert_admins_per_issue(
    async_client, async_session, people, monkeypatch
):
    from app.services import geo_service

    def no_worker(issue, db, *, notify_admins_if_unassigned=True):
        assert notify_admins_if_unassigned is False
        return False

    monkeypatch.setattr(geo_service, "auto_assign", no_worker)
    for _ in range(3):
        await _issue(async_session, people)
    await _issue(async_session, people, ward_key="other_ward")

    response = await async_client.post(
        f"{ISSUES}/auto-assign-open", headers=auth_header(people["ward_admin"])
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"] == {"assigned": 0, "skipped": 3, "total_open": 3}
    alerts = await async_session.scalar(
        select(func.count())
        .select_from(Notification)
        .where(Notification.user_id == people["super_admin"].id)
    )
    assert alerts == 0


async def test_auto_assign_sweep_assigns_escalated_issues_first(
    async_client, async_session, people, monkeypatch
):
    from app.services import geo_service

    worker = await _worker(async_session, people)
    tried: list[uuid.UUID] = []

    def assign_to_worker(issue, db, *, notify_admins_if_unassigned=True):
        tried.append(issue.id)
        issue.assigned_worker_id = worker.id
        issue.status = IssueStatus.ASSIGNED
        return True

    monkeypatch.setattr(geo_service, "auto_assign", assign_to_worker)
    older = await _issue(async_session, people)
    escalated = await _issue(async_session, people, is_escalated=True)

    response = await async_client.post(
        "/api/v1/admin/issues/auto-assign-open",
        headers=auth_header(people["ward_admin"]),
        params={"limit": 1},
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"] == {"assigned": 1, "skipped": 0, "total_open": 2}
    assert tried == [escalated.id]
    assert (await _fresh(async_session, older.id)).assigned_worker_id is None


# ── Export ────────────────────────────────────────────────────────────────────


async def test_export_neutralises_formulas_and_keeps_to_the_area(
    async_client, async_session, people
):
    await _issue(async_session, people, description='=HYPERLINK("http://evil","x")')
    await _issue(async_session, people, ward_key="other_ward", description="not yours")

    response = await async_client.get(f"{ISSUES}/export", headers=auth_header(people["ward_admin"]))

    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/csv")
    assert response.headers["x-export-truncated"] == "false"
    lines = response.text.strip().splitlines()
    assert len(lines) == 2
    assert "'=HYPERLINK" in lines[1]
    assert "not yours" not in response.text


@pytest.mark.parametrize("path", [f"{ISSUES}/export", "/api/v1/admin/issues/export"])
async def test_export_returns_422_for_an_unknown_status(async_client, people, path):
    response = await async_client.get(
        path, headers=auth_header(people["ward_admin"]), params={"status": "escalated"}
    )

    assert response.status_code == 422


async def test_neutralise_formula_prefixes_only_formula_starts():
    from app.services.issue_export_service import neutralise_formula

    assert neutralise_formula("=1+1") == "'=1+1"
    assert neutralise_formula("-5 degrees") == "'-5 degrees"
    assert neutralise_formula("Main road") == "Main road"
    assert neutralise_formula(None) == ""


# ── Squads ────────────────────────────────────────────────────────────────────


async def _create_squad(async_client, admin, issue, lead, assistants=(), **fields):
    return await async_client.post(
        f"{ISSUES}/{issue.id}/squad",
        headers=auth_header(admin),
        json={
            "lead_worker_id": str(lead.id),
            "assistant_ids": [str(assistant.id) for assistant in assistants],
            **fields,
        },
    )


async def test_squad_create_gives_the_lead_the_issue_and_tells_every_member(
    async_client, async_session, people
):
    issue = await _issue(async_session, people)
    lead = await _worker(async_session, people, name="Lead")
    helper = await _worker(async_session, people, name="Helper")

    response = await _create_squad(
        async_client, people["ward_admin"], issue, lead, [helper], notes="Fallen tree"
    )

    assert response.status_code == 201, response.text
    squad = response.json()["data"]
    assert squad["lead_worker"]["name"] == "Lead"
    assert [member["name"] for member in squad["assistants"]] == ["Helper"]
    fresh = await _fresh(async_session, issue.id)
    assert (fresh.assigned_worker_id, fresh.status) == (lead.id, IssueStatus.ASSIGNED)
    told = await async_session.scalar(
        select(func.count())
        .select_from(Notification)
        .where(Notification.user_id.in_([lead.id, helper.id]))
    )
    assert told == 2


@pytest.mark.parametrize("who", ["unknown assistant", "assistant elsewhere", "lead elsewhere"])
async def test_squad_create_returns_404_for_a_member_not_working_in_the_area(
    async_client, async_session, people, who
):
    issue = await _issue(async_session, people)
    local = await _worker(async_session, people)
    outsider = await _worker(async_session, people, ward_key="other_ward")
    unknown = await make_async_user(async_session, UserRole.CITIZEN)
    lead, assistants = {
        "unknown assistant": (local, [unknown]),
        "assistant elsewhere": (local, [outsider]),
        "lead elsewhere": (outsider, []),
    }[who]

    response = await _create_squad(async_client, people["ward_admin"], issue, lead, assistants)

    assert response.status_code == 404, response.text
    squads = await async_session.scalar(
        select(func.count()).select_from(IssueSquad).where(IssueSquad.issue_id == issue.id)
    )
    assert squads == 0


async def test_squad_create_returns_400_for_a_resolved_issue(async_client, async_session, people):
    issue = await _issue(async_session, people, status=IssueStatus.RESOLVED)
    lead = await _worker(async_session, people)

    response = await _create_squad(async_client, people["ward_admin"], issue, lead)

    assert response.status_code == 400, response.text
    assert (await _fresh(async_session, issue.id)).status == IssueStatus.RESOLVED


async def test_squad_create_returns_409_for_a_second_squad(async_client, async_session, people):
    issue = await _issue(async_session, people)
    lead = await _worker(async_session, people)
    admin = people["ward_admin"]

    first = await _create_squad(async_client, admin, issue, lead)
    second = await _create_squad(async_client, admin, issue, lead)

    assert first.status_code == 201, first.text
    assert second.status_code == 409, second.text


async def test_squad_create_returns_422_for_a_worker_listed_twice(
    async_client, async_session, people
):
    issue = await _issue(async_session, people)
    lead = await _worker(async_session, people)

    response = await _create_squad(async_client, people["ward_admin"], issue, lead, [lead])

    assert response.status_code == 422, response.text


async def test_squad_read_returns_404_for_an_issue_outside_the_area(
    async_client, async_session, people
):
    issue = await _issue(async_session, people, ward_key="other_ward")
    lead = await _worker(async_session, people, ward_key="other_ward")
    async_session.add(IssueSquad(issue_id=issue.id, lead_worker_id=lead.id))
    await async_session.flush()

    response = await async_client.get(
        f"{ISSUES}/{issue.id}/squad", headers=auth_header(people["ward_admin"])
    )

    assert response.status_code == 404


# ── Telling the reporter (B43) ────────────────────────────────────────────────

REPORTER_ASSIGNED_TITLE = "A worker has your issue"


async def _reporter_notices(async_session, people):
    rows = await async_session.scalars(
        select(Notification.title).where(Notification.user_id == people["citizen"].id)
    )
    return rows.all()


async def test_bulk_assign_tells_the_reporter_once_for_an_issue_with_no_worker(
    async_client, async_session, people
):
    """The reporter was never told their issue had a worker; only an SMS was queued."""
    worker = await _worker(async_session, people)
    other_worker = await _worker(async_session, people)
    waiting = await _issue(async_session, people)
    reassigned = await _issue(
        async_session, people, assigned_worker_id=other_worker.id, status=IssueStatus.ASSIGNED
    )

    response = await _bulk(
        async_client,
        people["ward_admin"],
        [waiting, reassigned],
        "assign",
        worker_id=str(worker.id),
    )

    assert response.status_code == 200, response.text
    assert await _reporter_notices(async_session, people) == [REPORTER_ASSIGNED_TITLE]


async def test_auto_assign_sweep_tells_the_reporter_when_it_assigns(
    async_client, async_session, people, monkeypatch
):
    from app.services import geo_service

    worker = await _worker(async_session, people)

    def assign_to_worker(issue, db, *, notify_admins_if_unassigned=True):
        issue.assigned_worker_id = worker.id
        issue.status = IssueStatus.ASSIGNED
        return True

    monkeypatch.setattr(geo_service, "auto_assign", assign_to_worker)
    await _issue(async_session, people)

    response = await async_client.post(
        f"{ISSUES}/auto-assign-open", headers=auth_header(people["ward_admin"])
    )

    assert response.status_code == 200, response.text
    assert await _reporter_notices(async_session, people) == [REPORTER_ASSIGNED_TITLE]


# ── Export filters (C22) ──────────────────────────────────────────────────────


async def test_export_applies_priority_ai_flag_and_search_like_the_issue_list(
    async_client, async_session, people
):
    """The export took only status, type and ward, so it held issues the filtered list hid."""
    await _issue(
        async_session,
        people,
        description="burst main near the school",
        priority="urgent",
        ai_confidence=0.2,
    )
    await _issue(async_session, people, description="burst main by the temple", priority="low")
    await _issue(async_session, people, description="pothole near the school", priority="urgent")
    filters = {"priority": "urgent", "ai_flag": "low_confidence", "search": "burst"}
    headers = auth_header(people["ward_admin"])

    listed = await async_client.get(ISSUES, headers=headers, params=filters)
    exported = await async_client.get(f"{ISSUES}/export", headers=headers, params=filters)

    assert listed.status_code == exported.status_code == 200, exported.text
    listed_ids = {item["id"] for item in listed.json()["data"]["items"]}
    exported_ids = {line.split(",")[0] for line in exported.text.strip().splitlines()[1:]}
    assert len(exported_ids) == 1
    assert exported_ids == listed_ids


async def test_export_returns_422_for_an_unknown_priority_or_ai_flag(async_client, people):
    headers = auth_header(people["ward_admin"])

    priority = await async_client.get(
        f"{ISSUES}/export", headers=headers, params={"priority": "whenever"}
    )
    ai_flag = await async_client.get(
        f"{ISSUES}/export", headers=headers, params={"ai_flag": "suspicious"}
    )

    assert (priority.status_code, ai_flag.status_code) == (422, 422)

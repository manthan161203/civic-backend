"""Override grants take effect: a granted place joins the admin's area until expiry or revocation.

The grants were stored and listed, but no scope check read them, so a ward admin granted
another ward still saw nothing there. Now apply_admin_scope, user_scope_filter and
WardRepository.is_in_admin_scope allow every live grant.
"""

from datetime import timedelta

import pytest
import pytest_asyncio

from app.constants.enums import UserRole
from app.core.time import now_utc
from app.models.admin_override_model import AdminOverride
from tests.conftest import auth_header
from tests.support.async_db import make_async_issue, make_async_user

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def setting(async_session, async_hierarchy):
    """A ward admin in the test ward, and an issue and a worker in the other ward."""
    other_ward = async_hierarchy["other_ward"]
    reporter = await make_async_user(async_session)
    return dict(
        hierarchy=async_hierarchy,
        ward_admin=await make_async_user(
            async_session, UserRole.WARD_ADMIN, ward_id=async_hierarchy["ward"].id
        ),
        super_admin=await make_async_user(async_session, UserRole.ADMIN),
        issue=await make_async_issue(async_session, reporter, ward_id=other_ward.id),
        worker=await make_async_user(
            async_session, UserRole.WORKER, ward_id=other_ward.id, name="Other Worker"
        ),
    )


async def _grant(async_session, setting, scope_level, target_id, **fields):
    override = AdminOverride(
        granted_by_admin_id=setting["super_admin"].id,
        granted_to_admin_id=setting["ward_admin"].id,
        scope_level=scope_level,
        target_scope_id=target_id,
        reason="Flood response",
        **fields,
    )
    async_session.add(override)
    await async_session.flush()
    return override


async def _visible_issue_ids(async_client, admin):
    response = await async_client.get("/api/v1/admin/issues", headers=auth_header(admin))
    return {item["id"] for item in response.json()["data"]["items"]}


async def test_without_a_grant_the_other_ward_stays_out_of_reach(async_client, setting):
    assert str(setting["issue"].id) not in await _visible_issue_ids(
        async_client, setting["ward_admin"]
    )


async def test_a_ward_grant_opens_that_wards_issues_and_workers(
    async_client, async_session, setting
):
    await _grant(async_session, setting, "ward", setting["hierarchy"]["other_ward"].id)
    headers = auth_header(setting["ward_admin"])

    escalated = await async_client.post(
        f"/api/v1/admin/issues/{setting['issue'].id}/escalate", headers=headers
    )
    workers = await async_client.get("/api/v1/admin/workers", headers=headers)

    assert str(setting["issue"].id) in await _visible_issue_ids(async_client, setting["ward_admin"])
    assert escalated.status_code == 200, escalated.text
    assert "Other Worker" in {item["name"] for item in workers.json()["data"]["items"]}


async def test_a_district_grant_covers_its_wards(async_client, async_session, setting):
    await _grant(async_session, setting, "district", setting["hierarchy"]["other_district"].id)

    assert str(setting["issue"].id) in await _visible_issue_ids(async_client, setting["ward_admin"])


@pytest.mark.parametrize("ended", ["expired", "revoked"])
async def test_an_expired_or_revoked_grant_gives_nothing(
    async_client, async_session, setting, ended
):
    fields = (
        {"override_until": now_utc() - timedelta(minutes=1)}
        if ended == "expired"
        else {"revoked_at": now_utc()}
    )
    await _grant(async_session, setting, "ward", setting["hierarchy"]["other_ward"].id, **fields)

    assert str(setting["issue"].id) not in await _visible_issue_ids(
        async_client, setting["ward_admin"]
    )


async def test_granting_and_revoking_through_the_api_is_audited(
    async_client, async_session, setting
):
    headers = auth_header(setting["super_admin"])
    granted = await async_client.post(
        "/api/v1/admin/overrides",
        headers=headers,
        json={
            "target_admin_id": str(setting["ward_admin"].id),
            "scope_level": "ward",
            "target_scope_id": str(setting["hierarchy"]["other_ward"].id),
            "reason": "Flood response",
            "duration_minutes": 60,
        },
    )
    assert granted.status_code == 201, granted.text
    override_id = granted.json()["data"]["id"]
    assert str(setting["issue"].id) in await _visible_issue_ids(async_client, setting["ward_admin"])

    revoked = await async_client.post(
        f"/api/v1/admin/overrides/{override_id}/revoke", headers=headers
    )
    again = await async_client.post(
        f"/api/v1/admin/overrides/{override_id}/revoke", headers=headers
    )
    log = await async_client.get("/api/v1/admin/overrides/audit-log", headers=headers)

    assert revoked.status_code == 200, revoked.text
    assert again.status_code == 409
    assert str(setting["issue"].id) not in await _visible_issue_ids(
        async_client, setting["ward_admin"]
    )
    # Both rows share the test transaction's now(), so their order is not meaningful here.
    events = {entry["accessed_resource_type"] for entry in log.json()["data"]["items"]}
    assert events == {"override_revoke", "override_grant"}


async def test_override_grant_list_and_audit_log_show_names_not_only_ids(async_client, setting):
    """B57: the console showed "ward 8bfcf7e8" and admin "571489e8"."""
    headers = auth_header(setting["super_admin"])
    granted = await async_client.post(
        "/api/v1/admin/overrides",
        headers=headers,
        json={
            "target_admin_id": str(setting["ward_admin"].id),
            "scope_level": "ward",
            "target_scope_id": str(setting["hierarchy"]["other_ward"].id),
            "reason": "Flood response",
        },
    )

    live = await async_client.get("/api/v1/admin/overrides", headers=headers)
    log = await async_client.get("/api/v1/admin/overrides/audit-log", headers=headers)

    assert granted.status_code == 201, granted.text
    assert granted.json()["data"]["target_scope_name"] == "Other Ward"
    [grant] = live.json()["data"]["items"]
    assert (grant["admin_name"], grant["target_scope_name"]) == (
        setting["ward_admin"].name,
        "Other Ward",
    )
    [entry] = log.json()["data"]["items"]
    assert (entry["admin_name"], entry["target_scope_name"]) == (
        setting["ward_admin"].name,
        "Other Ward",
    )


@pytest.mark.parametrize(
    ("change", "status"),
    [
        ({"target_scope_id": "00000000-0000-0000-0000-000000000000"}, 404),
        ({"duration_minutes": 0}, 422),
        ({"scope_level": "state"}, 422),
    ],
)
async def test_a_grant_must_name_a_real_place_and_a_positive_duration(
    async_client, setting, change, status
):
    body = {
        "target_admin_id": str(setting["ward_admin"].id),
        "scope_level": "ward",
        "target_scope_id": str(setting["hierarchy"]["other_ward"].id),
        "reason": "Flood response",
        **change,
    }

    response = await async_client.post(
        "/api/v1/admin/overrides", headers=auth_header(setting["super_admin"]), json=body
    )

    assert response.status_code == status


async def test_only_the_super_admin_grants(async_client, setting):
    response = await async_client.post(
        "/api/v1/admin/overrides",
        headers=auth_header(setting["ward_admin"]),
        json={
            "target_admin_id": str(setting["ward_admin"].id),
            "scope_level": "ward",
            "target_scope_id": str(setting["hierarchy"]["other_ward"].id),
            "reason": "Flood response",
        },
    )

    assert response.status_code == 403

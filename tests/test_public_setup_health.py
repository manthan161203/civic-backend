"""First-run setup, the public leaderboard and map, and the health probes, on the async session.

Before this:
- setup stored a bare 10-digit phone as typed, so the first admin could never sign in
  (sign-in looks the phone up as +91...); two parallel setup calls could both create an admin;
- the integrity report always read "degraded": its soft-delete check asked for an issue
  status that does not exist and failed every time;
- the public map accepted a negative radius.

The integrity access tests are ported from test_authz.py.
"""

from datetime import timedelta

import pytest
import pytest_asyncio
from sqlalchemy import func, select

from app.constants.enums import IssueStatus, UserRole
from app.core.time import now_utc
from app.models.user_model import User
from tests.conftest import auth_header
from tests.support.async_db import make_async_issue, make_async_user

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def no_admins(async_session):
    """Setup is open only while no admin exists: make sure this test starts with none."""
    admins = await async_session.scalar(
        select(func.count()).select_from(User).where(User.role == UserRole.ADMIN)
    )
    assert admins == 0


# ── Setup ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("path", ["/api/v1/setup/admin", "/setup/admin"])
async def test_setup_creates_the_first_admin_with_a_normalised_phone(
    async_client, async_session, no_admins, path
):
    response = await async_client.post(path, json={"phone": "9876543219", "name": "First Admin"})

    assert response.status_code == 201, response.text
    admin = await async_session.scalar(select(User).where(User.role == UserRole.ADMIN))
    assert admin.phone == "+919876543219"


async def test_setup_status_says_whether_an_admin_exists(async_client, async_session):
    before = await async_client.get("/api/v1/setup/status")
    await make_async_user(async_session, UserRole.ADMIN, is_active=False)
    after = await async_client.get("/setup/status")

    assert before.json()["data"] == {"setup_required": True}
    assert after.json() == {"setup_required": False}


async def test_setup_returns_403_once_any_admin_exists_even_inactive(async_client, async_session):
    await make_async_user(async_session, UserRole.ADMIN, is_active=False)

    response = await async_client.post(
        "/api/v1/setup/admin", json={"phone": "+919876543217", "name": "Second Admin"}
    )

    assert response.status_code == 403, response.text


async def test_setup_returns_409_for_a_phone_already_registered(
    async_client, async_session, no_admins
):
    await make_async_user(async_session, phone="+919876543216")

    response = await async_client.post(
        "/api/v1/setup/admin", json={"phone": "9876543216", "name": "First Admin"}
    )

    assert response.status_code == 409, response.text


async def test_setup_takes_the_setup_lock_before_checking(
    async_client, async_session, no_admins, monkeypatch
):
    """Two parallel calls could both find no admin; the lock makes them take turns."""
    from app.repositories.user_repository import UserRepository

    steps: list[str] = []
    lock = UserRepository.lock_first_admin_setup
    check = UserRepository.has_any_super_admin

    async def locking(self):
        steps.append("lock")
        await lock(self)

    async def checking(self):
        steps.append("check")
        return await check(self)

    monkeypatch.setattr(UserRepository, "lock_first_admin_setup", locking)
    monkeypatch.setattr(UserRepository, "has_any_super_admin", checking)

    await async_client.post(
        "/api/v1/setup/admin", json={"phone": "+919876543215", "name": "First Admin"}
    )

    assert steps[:2] == ["lock", "check"]


@pytest.mark.parametrize(
    "body",
    [
        {"phone": "12345", "name": "First Admin"},
        {"phone": "+919876543214", "name": "F"},
        {"phone": "+919876543214", "name": "First Admin", "language": "fr"},
    ],
)
async def test_setup_returns_422_for_a_bad_body(async_client, body):
    response = await async_client.post("/api/v1/setup/admin", json=body)

    assert response.status_code == 422, response.text


async def test_setup_in_production_needs_the_setup_token(async_client, no_admins, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "SETUP_TOKEN", "the-token")
    body = {"phone": "+919876543213", "name": "First Admin"}

    refused = await async_client.post("/api/v1/setup/admin", json=body)
    wrong = await async_client.post(
        "/api/v1/setup/admin", json=body, headers={"X-Setup-Token": "guess"}
    )
    accepted = await async_client.post(
        "/api/v1/setup/admin", json=body, headers={"X-Setup-Token": "the-token"}
    )

    assert (refused.status_code, wrong.status_code) == (403, 403)
    assert accepted.status_code == 201, accepted.text


# ── Public ────────────────────────────────────────────────────────────────────


async def test_public_leaderboard_ranks_wards_with_enough_issues(async_client, async_session):
    reporter = await make_async_user(async_session)
    for ward, statuses in (
        ("Good Ward", [IssueStatus.RESOLVED] * 3),
        ("Slow Ward", [IssueStatus.OPEN] * 3),
        ("Tiny Ward", [IssueStatus.RESOLVED]),
    ):
        for issue_status in statuses:
            await make_async_issue(
                async_session,
                reporter,
                ward=ward,
                status=issue_status,
                created_at=now_utc() - timedelta(hours=30),
                resolved_at=now_utc() - timedelta(hours=20)
                if issue_status == IssueStatus.RESOLVED
                else None,
            )

    v1 = await async_client.get("/api/v1/public/leaderboard")
    legacy = await async_client.get("/public/leaderboard")

    assert v1.status_code == 200, v1.text
    wards = [(entry["rank"], entry["ward"]) for entry in v1.json()["data"]]
    assert wards[:2] == [(1, "Good Ward"), (2, "Slow Ward")]
    assert "Tiny Ward" not in {ward for _, ward in wards}
    assert legacy.json()[0]["ward"] == "Good Ward"


async def test_public_map_hides_closed_and_deleted_issues(async_client, async_session):
    reporter = await make_async_user(async_session)
    shown = await make_async_issue(async_session, reporter)
    await make_async_issue(async_session, reporter, status=IssueStatus.CLOSED)
    await make_async_issue(async_session, reporter, is_deleted=True)

    response = await async_client.get(
        "/api/v1/public/issues/map", params={"lat": 22.3, "lng": 71.2, "radius_km": 1}
    )

    assert response.status_code == 200, response.text
    markers = response.json()["data"]
    assert [marker["id"] for marker in markers] == [str(shown.id)[:8]]
    assert "reporter_id" not in markers[0]


@pytest.mark.parametrize(
    ("params", "status_code"),
    [
        ({"lat": 23.0, "lng": 72.0, "radius_km": -5}, 422),
        ({"lat": 23.0, "lng": 72.0, "radius_km": 0}, 422),
        ({"lat": 23.0}, 400),
        ({"status": "escalated"}, 422),
    ],
)
@pytest.mark.parametrize("path", ["/api/v1/public/issues/map", "/public/issues/map"])
async def test_public_map_rejects_bad_parameters(async_client, path, params, status_code):
    response = await async_client.get(path, params=params)

    assert response.status_code == status_code, response.text


# ── Health ────────────────────────────────────────────────────────────────────


async def test_health_integrity_requires_the_super_admin(async_client, async_session):
    citizen = await make_async_user(async_session)

    assert (await async_client.get("/health/integrity")).status_code == 401
    forbidden = await async_client.get("/health/integrity", headers=auth_header(citizen))
    assert forbidden.status_code == 403


async def test_health_integrity_is_healthy_on_consistent_data(async_client, async_session):
    admin = await make_async_user(async_session, UserRole.ADMIN)
    reporter = await make_async_user(async_session)
    await make_async_issue(async_session, reporter, is_deleted=True, deleted_at=now_utc())

    response = await async_client.get("/health/integrity", headers=auth_header(admin))

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "healthy", response.json()
    assert response.json()["checks"] == {"passed": 3, "failed": 0}


async def test_health_integrity_reports_a_deleted_issue_with_no_deletion_time(
    async_client, async_session
):
    admin = await make_async_user(async_session, UserRole.ADMIN)
    reporter = await make_async_user(async_session)
    await make_async_issue(async_session, reporter, is_deleted=True)

    response = await async_client.get("/health/integrity", headers=auth_header(admin))

    assert response.json()["status"] == "degraded"
    assert response.json()["issues"] == ["1 deleted issues with no deletion time"]


@pytest.mark.parametrize("path", ["/", "/health/", "/health/live", "/health/ready"])
async def test_health_probes_answer_without_signing_in(async_client, path):
    response = await async_client.get(path)

    assert response.status_code == 200, response.text
    assert "success" not in response.json(), "probes stay outside the envelope"


async def test_health_ready_returns_503_when_the_database_does_not_answer(
    async_client, monkeypatch
):
    from app.services import health_service

    async def unreachable(session):
        return False

    monkeypatch.setattr(health_service, "is_database_reachable", unreachable)

    response = await async_client.get("/health/ready")

    assert response.status_code == 503
    assert response.json()["status"] == "not_ready"

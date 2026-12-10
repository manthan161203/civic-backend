"""/api/v1/me and the legacy /auth profile paths: profile edits, scope safety, deletion, export."""

import uuid
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from sqlalchemy import func, select

from app.constants.enums import UserRole
from app.models.location_model import District, Taluka, Ward
from app.models.reward_model import RewardTransaction
from app.repositories.user_repository import UserRepository
from app.services.otp_service import OtpPurpose, issue_otp
from tests.conftest import auth_header
from tests.support.async_db import make_async_user

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def wards(async_session):
    district = District(id=uuid.uuid4(), name="Profile District", state_name="Gujarat")
    async_session.add(district)
    await async_session.flush()
    taluka = Taluka(id=uuid.uuid4(), name="Profile Taluka", district_id=district.id)
    async_session.add(taluka)
    await async_session.flush()
    home = Ward(id=uuid.uuid4(), name="Home Ward", ward_number=1, taluka_id=taluka.id)
    other = Ward(id=uuid.uuid4(), name="Other Ward", ward_number=2, taluka_id=taluka.id)
    async_session.add_all([home, other])
    await async_session.flush()
    return {"home": home, "other": other}


# ── Scope safety (moved from test_authz) ──────────────────────────────────────


async def test_ward_admin_cannot_reassign_own_ward(async_client, async_session, wards):
    """ward_id on an admin is their jurisdiction; a self-service edit would let a
    ward admin take over another ward with one request."""
    ward_admin = await make_async_user(async_session, UserRole.WARD_ADMIN, ward_id=wards["home"].id)

    versioned = await async_client.patch(
        "/api/v1/me", headers=auth_header(ward_admin), json={"ward_id": str(wards["other"].id)}
    )

    assert versioned.status_code == 403
    assert ward_admin.ward_id == wards["home"].id


async def test_taluka_and_district_are_not_accepted_from_profile(async_client, async_session):
    citizen = await make_async_user(async_session)

    response = await async_client.patch(
        "/api/v1/me",
        headers=auth_header(citizen),
        json={"taluka_id": str(uuid.uuid4()), "district_id": str(uuid.uuid4())},
    )

    # Unknown fields are ignored; what matters is that nothing was written.
    assert response.status_code == 200
    assert response.json()["data"].get("taluka_id") is None
    assert response.json()["data"].get("district_id") is None


async def test_citizen_can_set_home_ward_and_unknown_ward_returns_404(
    async_client, async_session, wards
):
    citizen = await make_async_user(async_session)

    set_home = await async_client.patch(
        "/api/v1/me", headers=auth_header(citizen), json={"ward_id": str(wards["home"].id)}
    )
    unknown = await async_client.patch(
        "/api/v1/me", headers=auth_header(citizen), json={"ward_id": str(uuid.uuid4())}
    )

    assert set_home.status_code == 200
    assert set_home.json()["data"]["ward_id"] == str(wards["home"].id)
    assert unknown.status_code == 404


async def test_profile_rejects_an_email_another_account_uses(async_client, async_session):
    await make_async_user(async_session, email="taken@example.com")
    citizen = await make_async_user(async_session)

    response = await async_client.patch(
        "/api/v1/me", headers=auth_header(citizen), json={"email": "taken@example.com"}
    )

    assert response.status_code == 409


# ── Account deletion (moved from test_phase8_endpoints) ───────────────────────


async def test_account_deletion_deactivates_and_retires_the_session(async_client, async_session):
    user = await make_async_user(async_session)
    header = auth_header(user)

    response = await async_client.delete("/api/v1/me", headers=header)

    assert response.status_code == 200, response.text
    assert user.is_active is False
    assert user.tokens_valid_from is not None
    assert (await async_client.get("/api/v1/me", headers=header)).status_code == 401


async def test_account_deletion_erases_personal_fields_from_the_account(
    async_client, async_session
):
    user = await make_async_user(async_session)
    user.email = f"erase-{uuid.uuid4().hex[:8]}@example.in"
    user.email_verified_at = datetime(2026, 12, 1, tzinfo=UTC)
    user.name = "Erase Me"
    user.google_id = f"google-{uuid.uuid4().hex}"
    user.aadhar_hash = uuid.uuid4().hex
    user.aadhar_verified = True
    user.password_hash = "argon2-hash"  # pragma: allowlist secret
    user.profile_photo_url = "/uploads/profiles/erase-me.jpg"
    await async_session.flush()
    phone = user.phone

    response = await async_client.delete("/api/v1/me", headers=auth_header(user))

    assert response.status_code == 200, response.text
    await async_session.refresh(user)
    assert user.phone is None
    assert user.email is None
    assert user.email_verified_at is None
    assert user.name is None
    assert user.google_id is None
    assert user.aadhar_hash is None
    assert user.aadhar_verified is False
    assert user.password_hash is None
    assert user.profile_photo_url is None
    # The number is free again: a new account can be opened with it.
    assert await UserRepository(async_session).find_by_phone(phone) is None


async def test_account_deletion_removes_reward_rows(async_client, async_session):
    from app.services.rewards_service import award_event

    user = await make_async_user(async_session)
    user_id = user.id
    await async_session.run_sync(
        lambda sync_session: award_event(
            sync_session, user_id, "report_issue", reference_id=uuid.uuid4()
        )
    )

    response = await async_client.delete("/api/v1/me", headers=auth_header(user))

    remaining = await async_session.scalar(
        select(func.count())
        .select_from(RewardTransaction)
        .where(RewardTransaction.user_id == user_id)
    )
    assert response.status_code == 200
    assert remaining == 0


async def test_account_deletion_removes_the_profile_photo_file(
    async_client, async_session, monkeypatch
):
    from app.services import profile_service

    removed: list[str] = []
    monkeypatch.setattr(profile_service, "delete_image", lambda url: removed.append(url) or True)
    user = await make_async_user(async_session)
    user.profile_photo_url = "/uploads/profiles/remove-me.jpg"
    await async_session.flush()

    response = await async_client.delete("/api/v1/me", headers=auth_header(user))

    assert response.status_code == 200, response.text
    assert removed == ["/uploads/profiles/remove-me.jpg"]


async def test_account_deletion_on_request_erases_the_account_found_by_phone(async_session):
    from app.services.profile_service import delete_account_on_request

    user = await make_async_user(async_session)
    user.name = "Asked By Email"
    await async_session.flush()
    local_number = user.phone.removeprefix("+91")

    deleted_id = await delete_account_on_request(async_session, phone=local_number)

    await async_session.refresh(user)
    assert deleted_id == user.id
    assert user.is_active is False
    assert user.phone is None
    assert user.name is None


async def test_account_deletion_on_request_finds_nothing_for_an_unknown_or_deleted_account(
    async_session,
):
    from app.services.profile_service import delete_account_on_request

    user = await make_async_user(async_session)
    user.email = f"gone-{uuid.uuid4().hex[:8]}@example.in"
    user.is_active = False
    await async_session.flush()

    assert await delete_account_on_request(async_session, phone="+910000000000") is None
    assert await delete_account_on_request(async_session, email=user.email) is None


# ── Export and providers ──────────────────────────────────────────────────────


async def test_export_has_a_parseable_timestamp(async_client, async_session):
    """`exported_at` was built as isoformat() + "Z", giving "+00:00Z", which no parser accepts."""
    user = await make_async_user(async_session)

    response = await async_client.get("/api/v1/me/export", headers=auth_header(user))

    assert response.status_code == 200, response.text
    exported_at = response.json()["data"]["exported_at"]
    assert not exported_at.endswith("+00:00Z")
    assert datetime.fromisoformat(exported_at.replace("Z", "+00:00"))
    assert response.json()["data"]["profile"]["id"] == str(user.id)


async def test_providers_report_what_is_linked(async_client, async_session):
    user = await make_async_user(async_session, google_id="g-123")

    response = await async_client.get("/api/v1/me/providers", headers=auth_header(user))

    assert response.json()["data"] == {
        "phone": user.phone,
        "email": None,
        "google_linked": True,
        "aadhar_verified": False,
    }


# ── Phone number changes need a code ──────────────────────────────────────────


async def test_profile_edit_refuses_a_new_phone_number(async_client, async_session):
    """Setting the phone from the profile skipped the code check: anyone could claim
    a number nobody had registered yet, and its real owner, signing in with a code
    later, landed in that account."""
    user = await make_async_user(async_session)
    original_phone = user.phone

    versioned = await async_client.patch(
        "/api/v1/me", headers=auth_header(user), json={"phone": "+919777766666"}
    )

    assert versioned.status_code == 400
    assert "code" in versioned.json()["message"]
    assert user.phone == original_phone


async def test_profile_edit_accepts_the_current_phone_unchanged(async_client, async_session):
    """Older app builds send the phone back with every edit; that must keep working."""
    user = await make_async_user(async_session)

    response = await async_client.patch(
        "/api/v1/me", headers=auth_header(user), json={"phone": user.phone, "name": "Same Phone"}
    )

    assert response.status_code == 200
    assert response.json()["data"]["name"] == "Same Phone"


async def test_a_user_without_a_phone_adds_one_through_the_code_flow(async_client, async_session):
    from app.services.otp_service import OtpPurpose, issue_otp

    user = await make_async_user(async_session, phone=None, google_id="g-no-phone")
    new_phone = "+919777755555"
    code = await issue_otp(async_session, new_phone, OtpPurpose.PHONE_CHANGE)

    response = await async_client.post(
        "/api/v1/me/phone/verify",
        headers=auth_header(user),
        json={"new_phone": new_phone, "code": code},
    )

    assert response.status_code == 200
    assert response.json()["data"]["phone"] == new_phone


async def test_profile_email_change_returns_409_when_a_parallel_request_took_the_email(
    async_client, async_session, monkeypatch
):
    await make_async_user(async_session, email="raced@example.com")
    citizen = await make_async_user(async_session)
    monkeypatch.setattr(UserRepository, "is_email_taken", AsyncMock(return_value=False))

    response = await async_client.patch(
        "/api/v1/me", headers=auth_header(citizen), json={"email": "raced@example.com"}
    )

    assert response.status_code == 409, response.text


async def test_phone_change_returns_409_when_a_parallel_request_took_the_number(
    async_client, async_session, monkeypatch
):
    await make_async_user(async_session, phone="+919811100002")
    citizen = await make_async_user(async_session)
    code = await issue_otp(async_session, "+919811100002", OtpPurpose.PHONE_CHANGE)
    monkeypatch.setattr(UserRepository, "is_phone_taken", AsyncMock(return_value=False))

    response = await async_client.post(
        "/api/v1/me/phone/verify",
        headers=auth_header(citizen),
        json={"new_phone": "+919811100002", "code": code},
    )

    assert response.status_code == 409, response.text

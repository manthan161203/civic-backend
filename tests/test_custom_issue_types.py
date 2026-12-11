"""Custom issue types on /api/v1 and the legacy paths (B20).

Before this, any admin approved a type for the whole state, and two reports introducing the
same new label at once both tried to insert it; the second failed on the unique slug and
the citizen's report was lost with a 500.
"""

import asyncio
import uuid

import pytest
from sqlalchemy import delete, select

from app.constants.enums import UserRole
from app.models.custom_issue_type_model import CustomIssueType
from app.models.user_model import User
from app.repositories.custom_issue_type_repository import CustomIssueTypeRepository
from tests.conftest import auth_header
from tests.support.async_db import make_async_user

pytest_plugins = ["tests.support.async_db", "tests.support.concurrency"]

pytestmark = pytest.mark.asyncio


async def _custom_type(async_session, label="Fallen tree", *, is_approved=False):
    custom_type = CustomIssueType(
        id=uuid.uuid4(),
        label=label,
        slug=f"{label.lower().replace(' ', '_')}_{uuid.uuid4().hex[:6]}",
        is_approved=is_approved,
    )
    async_session.add(custom_type)
    await async_session.flush()
    return custom_type


async def test_only_the_state_admin_approves_a_type(async_client, async_session, async_hierarchy):
    ward_admin = await make_async_user(
        async_session, UserRole.WARD_ADMIN, ward_id=async_hierarchy["ward"].id
    )
    super_admin = await make_async_user(async_session, UserRole.ADMIN)
    custom_type = await _custom_type(async_session)

    by_ward_admin = await async_client.post(
        f"/api/v1/admin/custom-issue-types/{custom_type.id}/approve",
        headers=auth_header(ward_admin),
    )
    by_state_admin = await async_client.post(
        f"/api/v1/admin/custom-issue-types/{custom_type.id}/approve",
        headers=auth_header(super_admin),
    )

    assert by_ward_admin.status_code == 403
    assert by_state_admin.status_code == 200, by_state_admin.text
    assert by_state_admin.json()["data"]["is_approved"] is True


async def _as_state_admin(async_client, async_session, method, path, **kwargs):
    super_admin = await make_async_user(async_session, UserRole.ADMIN)
    return await async_client.request(
        method,
        f"/api/v1/admin/custom-issue-types/{path}",
        headers=auth_header(super_admin),
        **kwargs,
    )


async def _approved_labels(async_client, async_session):
    citizen = await make_async_user(async_session)
    response = await async_client.get("/api/v1/custom-issue-types", headers=auth_header(citizen))
    return [item["label"] for item in response.json()["data"]]


async def test_unapproving_a_type_stops_offering_it_to_citizens(async_client, async_session):
    """B58: one wrong click on Approve offered a label to every citizen for good."""
    custom_type = await _custom_type(async_session, "TEST broken bench", is_approved=True)

    response = await _as_state_admin(
        async_client, async_session, "POST", f"{custom_type.id}/unapprove"
    )

    assert response.status_code == 200, response.text
    assert response.json()["data"]["is_approved"] is False
    assert "TEST broken bench" not in await _approved_labels(async_client, async_session)


async def test_renaming_a_type_changes_its_label_and_slug(async_client, async_session):
    custom_type = await _custom_type(async_session, "Brokn bench", is_approved=True)

    response = await _as_state_admin(
        async_client,
        async_session,
        "PATCH",
        str(custom_type.id),
        json={"label": "  Broken bench  "},
    )

    assert response.status_code == 200, response.text
    assert (response.json()["data"]["label"], response.json()["data"]["slug"]) == (
        "Broken bench",
        "broken_bench",
    )
    assert "Broken bench" in await _approved_labels(async_client, async_session)


async def test_renaming_a_type_to_another_types_name_returns_409(async_client, async_session):
    taken = CustomIssueType(id=uuid.uuid4(), label="Stray cattle", slug="stray_cattle")
    async_session.add(taken)
    custom_type = await _custom_type(async_session, "Stray catle")

    clash = await _as_state_admin(
        async_client, async_session, "PATCH", str(custom_type.id), json={"label": "Stray Cattle"}
    )
    no_letters = await _as_state_admin(
        async_client, async_session, "PATCH", str(custom_type.id), json={"label": "!!!"}
    )

    assert clash.status_code == 409, clash.text
    assert no_letters.status_code == 422, no_letters.text


async def test_deleting_a_type_removes_it_and_a_new_use_starts_over_unapproved(
    async_client, async_session
):
    custom_type = await _custom_type(async_session, "Fallen sign", is_approved=True)
    slug = custom_type.slug
    citizen = await make_async_user(async_session)

    response = await _as_state_admin(async_client, async_session, "DELETE", str(custom_type.id))
    await CustomIssueTypeRepository(async_session).count_use(slug, "Fallen sign", citizen.id)
    again = await async_session.scalar(
        select(CustomIssueType)
        .where(CustomIssueType.slug == slug)
        .execution_options(populate_existing=True)
    )

    assert response.status_code == 204, response.text
    assert again.id != custom_type.id
    assert (again.is_approved, again.usage_count) == (False, 1)
    assert "Fallen sign" not in await _approved_labels(async_client, async_session)


@pytest.mark.parametrize(
    ("method", "path_suffix", "body"),
    [
        ("POST", "/unapprove", None),
        ("PATCH", "", {"label": "Renamed"}),
        ("DELETE", "", None),
    ],
)
async def test_only_the_state_admin_changes_a_type(
    async_client, async_session, async_hierarchy, method, path_suffix, body
):
    ward_admin = await make_async_user(
        async_session, UserRole.WARD_ADMIN, ward_id=async_hierarchy["ward"].id
    )
    custom_type = await _custom_type(async_session, is_approved=True)

    by_ward_admin = await async_client.request(
        method,
        f"/api/v1/admin/custom-issue-types/{custom_type.id}{path_suffix}",
        headers=auth_header(ward_admin),
        json=body,
    )
    unknown = await _as_state_admin(
        async_client, async_session, method, f"{uuid.uuid4()}{path_suffix}", json=body
    )

    assert by_ward_admin.status_code == 403
    assert unknown.status_code == 404


async def test_citizens_see_only_approved_types(async_client, async_session):
    citizen = await make_async_user(async_session)
    approved = await _custom_type(async_session, "Open manhole", is_approved=True)
    await _custom_type(async_session, "Loud party")

    versioned = await async_client.get("/api/v1/custom-issue-types", headers=auth_header(citizen))

    assert [item["id"] for item in versioned.json()["data"]] == [str(approved.id)]


async def test_two_first_uses_of_a_new_label_count_twice(committing_session_factory):
    suggester = User(id=uuid.uuid4(), phone=f"+9195{uuid.uuid4().int % 10**8:08d}", role="citizen")
    slug = f"race_label_{uuid.uuid4().hex[:8]}"
    async with committing_session_factory() as session:
        session.add(suggester)
        await session.commit()
    try:

        async def use_label() -> None:
            async with committing_session_factory() as session:
                await CustomIssueTypeRepository(session).count_use(slug, "Race label", suggester.id)
                await session.commit()

        await asyncio.gather(use_label(), use_label())

        async with committing_session_factory() as session:
            usage_count = await session.scalar(
                select(CustomIssueType.usage_count).where(CustomIssueType.slug == slug)
            )
        assert usage_count == 2
    finally:
        async with committing_session_factory() as session:
            await session.execute(delete(CustomIssueType).where(CustomIssueType.slug == slug))
            await session.execute(delete(User).where(User.id == suggester.id))
            await session.commit()

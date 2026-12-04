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
        f"/admin/custom-issue-types/{custom_type.id}/approve", headers=auth_header(ward_admin)
    )
    by_state_admin = await async_client.post(
        f"/api/v1/admin/custom-issue-types/{custom_type.id}/approve",
        headers=auth_header(super_admin),
    )

    assert by_ward_admin.status_code == 403
    assert by_state_admin.status_code == 200, by_state_admin.text
    assert by_state_admin.json()["data"]["is_approved"] is True


async def test_citizens_see_only_approved_types(async_client, async_session):
    citizen = await make_async_user(async_session)
    approved = await _custom_type(async_session, "Open manhole", is_approved=True)
    await _custom_type(async_session, "Loud party")

    versioned = await async_client.get("/api/v1/custom-issue-types", headers=auth_header(citizen))
    legacy = await async_client.get("/issues/custom-types", headers=auth_header(citizen))

    assert [item["id"] for item in versioned.json()["data"]] == [str(approved.id)]
    assert [item["id"] for item in legacy.json()] == [str(approved.id)]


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

"""The async layer that /api/v1 builds on: URL mapping, session isolation, base repository."""

import uuid

import pytest
from sqlalchemy import select

from app.core.database import build_async_database_url
from app.models.location import District
from app.repositories.base_repository import BaseRepository

pytest_plugins = ["tests.support.async_db"]


class DistrictRepository(BaseRepository[District]):
    model = District


def test_async_url_uses_asyncpg_and_maps_sslmode():
    url = build_async_database_url(
        "postgresql://civic@db.example:5432/civic?sslmode=require&connect_timeout=10"
    )

    assert url == "postgresql+asyncpg://civic@db.example:5432/civic?ssl=require"


@pytest.mark.asyncio
async def test_base_repository_finds_and_pages_rows(async_session):
    districts = [
        District(id=uuid.uuid4(), name=f"Async {n}", state_name="Gujarat") for n in range(3)
    ]
    async_session.add_all(districts)
    await async_session.flush()
    repository = DistrictRepository(async_session)

    found = await repository.find_by_id(districts[0].id)
    page, total = await repository.list_page(
        select(District).where(District.name.like("Async %")).order_by(District.name),
        offset=1,
        limit=1,
    )

    assert found is not None and found.name == "Async 0"
    assert total == 3
    assert [district.name for district in page] == ["Async 1"]


@pytest.mark.asyncio
async def test_async_session_commit_is_rolled_back_after_the_test(async_session):
    async_session.add(District(id=uuid.uuid4(), name="Committed in a test", state_name="Gujarat"))
    await async_session.commit()

    count = await async_session.scalar(
        select(District.id).where(District.name == "Committed in a test")
    )
    assert count is not None


@pytest.mark.asyncio
async def test_async_client_reaches_the_v1_router(async_client):
    response = await async_client.get("/api/v1/meta")

    assert response.status_code == 200
    assert response.json()["data"] == {"version": "1"}

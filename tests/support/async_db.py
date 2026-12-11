"""Async test fixtures: a rolled-back AsyncSession and an httpx client wired to it.

The async twin of ``db`` and ``client`` in ``tests/conftest.py``. Each test runs
inside a transaction on one connection; the session joins it with
``join_transaction_mode="create_savepoint"``, so a service's ``commit()`` only
releases a SAVEPOINT and the test's writes are rolled back at the end.

Use them in a test module with ``pytest_plugins = ["tests.support.async_db"]``.
"""

import uuid
from collections.abc import AsyncIterator

import httpx
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.constants.enums import UserRole
from app.core.database import build_async_database_url, get_async_session
from app.main import app
from app.models.user_model import User
from tests.conftest import TEST_DATABASE_URL


@pytest_asyncio.fixture
async def async_session(engine) -> AsyncIterator[AsyncSession]:
    """An AsyncSession whose writes vanish after the test. Depends on ``engine`` for the schema."""
    # NullPool: each test's event loop gets its own connection, never a pooled
    # one bound to a loop that has already closed.
    test_engine = create_async_engine(
        build_async_database_url(TEST_DATABASE_URL), poolclass=NullPool
    )
    async with test_engine.connect() as connection:
        transaction = await connection.begin()
        session = AsyncSession(
            bind=connection, expire_on_commit=False, join_transaction_mode="create_savepoint"
        )
        try:
            yield session
        finally:
            await session.close()
            await transaction.rollback()
    await test_engine.dispose()


@pytest_asyncio.fixture
async def async_client(async_session: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    """An httpx client calling the app in-process, with requests using ``async_session``."""

    async def override_session() -> AsyncIterator[AsyncSession]:
        yield async_session

    app.dependency_overrides[get_async_session] = override_session
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client
    finally:
        app.dependency_overrides.pop(get_async_session, None)


async def make_async_user(
    async_session: AsyncSession, role: UserRole = UserRole.CITIZEN, **fields
) -> User:
    """The async twin of ``make_user``: a flushed user with a unique, numeric phone."""
    defaults = dict(
        id=uuid.uuid4(),
        phone=f"+91{uuid.uuid4().int % 10**10:010d}",
        name=f"{role}-user",
        role=role,
        is_active=True,
        language="en",
    )
    defaults.update(fields)
    user = User(**defaults)
    async_session.add(user)
    await async_session.flush()
    return user


@pytest_asyncio.fixture
async def async_hierarchy(async_session: AsyncSession) -> dict:
    """The async twin of ``hierarchy``: two wards in two talukas of two districts."""
    from app.models.location_model import District, Taluka, Ward

    district = District(id=uuid.uuid4(), name="Test District", state_name="Gujarat")
    other_district = District(id=uuid.uuid4(), name="Other District", state_name="Gujarat")
    async_session.add_all([district, other_district])
    await async_session.flush()
    taluka = Taluka(id=uuid.uuid4(), name="Test Taluka", district_id=district.id)
    other_taluka = Taluka(id=uuid.uuid4(), name="Other Taluka", district_id=other_district.id)
    async_session.add_all([taluka, other_taluka])
    await async_session.flush()
    ward = Ward(id=uuid.uuid4(), name="Test Ward", ward_number=1, taluka_id=taluka.id)
    other_ward = Ward(id=uuid.uuid4(), name="Other Ward", ward_number=2, taluka_id=other_taluka.id)
    async_session.add_all([ward, other_ward])
    await async_session.flush()
    return {
        "district": district,
        "other_district": other_district,
        "taluka": taluka,
        "other_taluka": other_taluka,
        "ward": ward,
        "other_ward": other_ward,
    }


COVERED_WARD_CENTRE = (23.02, 72.57)


@pytest_asyncio.fixture
async def covered_ward(async_session: AsyncSession):
    """A ward centred on Ahmedabad (``COVERED_WARD_CENTRE``), so a report pinned within 10 km
    of it is filed there. A report with no ward near its pin is refused (B4)."""
    from app.models.location_model import District, Taluka, Ward

    district = District(id=uuid.uuid4(), name="Covered District", state_name="Gujarat")
    async_session.add(district)
    await async_session.flush()
    taluka = Taluka(id=uuid.uuid4(), name="Covered Taluka", district_id=district.id)
    async_session.add(taluka)
    await async_session.flush()
    latitude, longitude = COVERED_WARD_CENTRE
    ward = Ward(
        id=uuid.uuid4(),
        name="Covered Ward",
        ward_number=1,
        taluka_id=taluka.id,
        centroid_lat=latitude,
        centroid_lon=longitude,
    )
    async_session.add(ward)
    await async_session.flush()
    return ward


async def make_async_issue(async_session: AsyncSession, reporter: User, **fields):
    """A flushed issue reported by ``reporter``; ``fields`` override the defaults."""
    from app.models.issue_model import Issue

    defaults = dict(
        id=uuid.uuid4(),
        reporter_id=reporter.id,
        issue_type="pothole",
        description="test issue",
        latitude=22.3,
        longitude=71.2,
        status="open",
        priority="medium",
        severity="medium",
        before_photos=[],
        after_photos=[],
    )
    defaults.update(fields)
    issue = Issue(**defaults)
    async_session.add(issue)
    await async_session.flush()
    return issue

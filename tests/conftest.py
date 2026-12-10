"""
Shared pytest fixtures.
=======================

Every test runs against a **real Postgres**, not SQLite. The application uses
``UUID(as_uuid=True)``, ``JSON``, native ``Enum`` types, partial indexes and
``pg_try_advisory_lock`` — a SQLite substitute would either fail to create the
schema or, worse, quietly diverge from production behaviour on exactly the
timezone and constraint semantics these tests exist to pin down.

Isolation is by transaction rollback, not by re-creating the schema: each test
gets a connection with an open transaction, the session is bound to it, and the
transaction is rolled back at teardown. Tests are therefore independent and the
suite does not get slower as it grows.

Run with::

    docker compose --profile test run --rm tests

or, against a database you already have::

    TEST_DATABASE_URL=postgresql://civic:civic@localhost:5434/civic_test pytest
"""

import asyncio
import inspect
import itertools
import os
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

# Settings must be import-safe before anything pulls in app.core.config.
os.environ.setdefault("ENVIRONMENT", "development")
os.environ.setdefault("SECRET_KEY", "test-secret-key-not-for-production-use-0123456789abcdef")
os.environ.setdefault("SMS_BACKEND", "console")
os.environ.setdefault("EMAIL_BACKEND", "console")
# Codes go by SMS in tests, whatever a developer's .env says: OTP_DELIVERY=email in .env made
# every phone-code test take the email path and fail.
os.environ.setdefault("OTP_DELIVERY", "sms")
os.environ.setdefault("PUSH_BACKEND", "console")
os.environ.setdefault("AADHAAR_BACKEND", "console")
os.environ.setdefault("GOOGLE_AUTH_BACKEND", "console")
os.environ.setdefault("RUN_BACKGROUND_JOBS", "false")
os.environ.setdefault("LOG_TO_FILE", "false")
# A developer's .env may hold a real Gemini key. Without the live-test opt-in the suite must
# never call the model: tests that need it fake the client, and a real call costs money and
# changes the answer (the insight summary test once got a real summary instead of None).
if os.environ.get("RUN_LIVE_AI_TESTS") != "1":
    os.environ["GEMINI_API_KEY"] = ""

# A real SENTRY_DSN in a developer's .env turned every error a test provokes on purpose into a
# Sentry event. Tests never report to Sentry.
os.environ["SENTRY_DSN"] = ""

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    os.environ.get("DATABASE_URL", "postgresql://civic:civic@db:5432/civic"),
)
os.environ["DATABASE_URL"] = TEST_DATABASE_URL

from app.core.database import Base, build_async_database_url  # noqa: E402
from app.core.security import create_access_token  # noqa: E402
from app.models.location_model import District, Taluka, Ward  # noqa: E402
from app.models.user_model import User  # noqa: E402


@pytest.fixture(autouse=True)
def reset_rate_limits():
    """Rate-limit counters live in memory for the whole run; each test starts from zero."""
    from app.core.rate_limit import limiter

    limiter.reset()


# The async fixtures (async_session, async_client) live here for every test module.
pytest_plugins = ["tests.support.async_db"]


async def _rebuild_schema(database_url: str) -> None:
    schema_engine = create_async_engine(build_async_database_url(database_url), poolclass=NullPool)
    # Import every model so Base.metadata is complete before create_all.
    import app.models  # noqa: F401

    async with schema_engine.begin() as connection:
        await connection.run_sync(Base.metadata.drop_all)
        # The search indexes use pg_trgm; the migration creates the extension in real databases.
        await connection.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
        await connection.run_sync(Base.metadata.create_all)
    await schema_engine.dispose()


@pytest.fixture(scope="session")
def engine():
    """The test database, with the schema rebuilt from the models once per run.

    ``create_all`` is a no-op on a table that already exists — it never issues
    ``ALTER`` — so a stale schema in the persistent test volume would go unnoticed.
    Dropping first makes the schema a pure function of the models. Migrations are
    verified separately (``alembic upgrade head`` + ``alembic check``).

    Yields the database URL; sessions are made by ``async_session``.
    """
    # Refuse to do this to anything that is not obviously a scratch database.
    # TEST_DATABASE_URL comes from the environment, and a drop_all against a
    # developer's real database would be unrecoverable.
    db_name = make_url(TEST_DATABASE_URL).database or ""
    if "test" not in db_name.lower():
        raise RuntimeError(
            f"Refusing to rebuild the schema in database {db_name!r}: the suite "
            "drops every table, so TEST_DATABASE_URL must name a test database."
        )
    asyncio.run(_rebuild_schema(TEST_DATABASE_URL))
    yield TEST_DATABASE_URL


class SyncSessionHandle:
    """What a test asking for ``db`` holds until it runs: the rolled-back ``async_session``.

    The application has one engine, asyncpg. Sync ORM code (the outbox, notifications,
    rewards, the jobs) runs in production through ``AsyncSession.run_sync``, and so do the
    tests written against a sync ``Session``: ``pytest_pyfunc_call`` below runs such a test
    inside ``async_session.run_sync`` and passes it the real ``Session``. Fixtures that need
    the sync session call ``await db.run(work)``.
    """

    def __init__(self, async_session: AsyncSession, loop: asyncio.AbstractEventLoop):
        self.async_session = async_session
        self.loop = loop

    async def run(self, work, *args):
        return await self.async_session.run_sync(work, *args)


@pytest_asyncio.fixture(autouse=True)
async def _release_app_engine_connections():
    """Code under test that opens its own session (the jobs, the idempotency middleware) takes
    a connection from the app's pooled engine, bound to this test's event loop. Dispose of the
    pool after each test, so the next test, on a new loop, never gets that connection."""
    yield
    from app.core.database import async_engine

    await async_engine.dispose()


@pytest_asyncio.fixture
async def db(async_session):
    """A sync ``Session`` for the test, on ``async_session``, rolled back after it."""
    return SyncSessionHandle(async_session, asyncio.get_running_loop())


@pytest.hookimpl(tryfirst=True)
def pytest_pyfunc_call(pyfuncitem):
    """Run a sync test that takes ``db`` inside ``run_sync``, with ``db`` the real Session."""
    handle = pyfuncitem.funcargs.get("db")
    is_async_test = pyfuncitem.get_closest_marker(
        "asyncio"
    ) is not None or inspect.iscoroutinefunction(pyfuncitem.obj)
    if not isinstance(handle, SyncSessionHandle) or is_async_test:
        return None
    arguments = {name: pyfuncitem.funcargs[name] for name in pyfuncitem._fixtureinfo.argnames}

    def call(session):
        arguments["db"] = session
        return pyfuncitem.obj(**arguments)

    handle.loop.run_until_complete(handle.async_session.run_sync(call))
    return True


# ── Location hierarchy ────────────────────────────────────────────────────────


def build_hierarchy(db) -> dict:
    """Two wards in two different talukas of one district.

    Two of everything, because most of the authorization bugs this suite covers
    are only visible when you ask whether admin A can reach ward B.
    """
    district = District(id=uuid.uuid4(), name="Test District", state_name="Gujarat")
    other_district = District(id=uuid.uuid4(), name="Other District", state_name="Gujarat")
    db.add_all([district, other_district])
    db.flush()

    taluka = Taluka(id=uuid.uuid4(), name="Test Taluka", district_id=district.id)
    other_taluka = Taluka(id=uuid.uuid4(), name="Other Taluka", district_id=other_district.id)
    db.add_all([taluka, other_taluka])
    db.flush()

    ward = Ward(id=uuid.uuid4(), name="Test Ward", ward_number=1, taluka_id=taluka.id)
    other_ward = Ward(id=uuid.uuid4(), name="Other Ward", ward_number=2, taluka_id=other_taluka.id)
    db.add_all([ward, other_ward])
    db.flush()

    return {
        "district": district,
        "other_district": other_district,
        "taluka": taluka,
        "other_taluka": other_taluka,
        "ward": ward,
        "other_ward": other_ward,
    }


@pytest_asyncio.fixture
async def hierarchy(db):
    return await db.run(build_hierarchy)


# ── Users and tokens ──────────────────────────────────────────────────────────


_phone_counter = itertools.count(10_000_000)


def make_user(db, role="citizen", **kwargs) -> User:
    """Create and flush a user with a unique phone.

    The phone must be **numeric**: POST /auth/login decides whether an identifier
    is a phone or an email by whether it parses as digits, so a hex-derived
    value gets looked up in the email column and silently 401s.
    """
    serial = next(_phone_counter)
    defaults = dict(
        id=uuid.uuid4(),
        phone=f"+91{serial}",
        name=f"{role}-{serial}",
        role=role,
        is_active=True,
        language="en",
    )
    defaults.update(kwargs)
    user = User(**defaults)
    db.add(user)
    db.flush()
    return user


def auth_header(user: User) -> dict:
    """Bearer header carrying a valid access token for ``user``."""
    return {"Authorization": f"Bearer {create_access_token({'sub': str(user.id)})}"}


@pytest_asyncio.fixture
async def citizen(db):
    return await db.run(make_user, "citizen")


@pytest_asyncio.fixture
async def other_citizen(db):
    return await db.run(make_user, "citizen")


@pytest_asyncio.fixture
async def worker(db):
    return await db.run(make_user, "worker")


@pytest_asyncio.fixture
async def other_worker(db):
    return await db.run(make_user, "worker")


@pytest_asyncio.fixture
async def ward_admin(db, hierarchy):
    return await db.run(
        lambda session: make_user(session, "ward_admin", ward_id=hierarchy["ward"].id)
    )


@pytest_asyncio.fixture
async def other_ward_admin(db, hierarchy):
    return await db.run(
        lambda session: make_user(session, "ward_admin", ward_id=hierarchy["other_ward"].id)
    )


@pytest_asyncio.fixture
async def taluka_admin(db, hierarchy):
    return await db.run(
        lambda session: make_user(session, "taluka_admin", taluka_id=hierarchy["taluka"].id)
    )


@pytest_asyncio.fixture
async def super_admin(db):
    return await db.run(make_user, "admin")

"""Create the citizens a load test signs in as, and write their access tokens for k6.

Each virtual user needs its own account: rate limits count per user, and 500 password sign-ins
from one machine would hit the per-address sign-in limit long before the test starts. So this
script adds a "Load Test" district, taluka and ward, ``--users`` citizens in that ward, and
writes one access token per citizen (valid for ``ACCESS_TOKEN_EXPIRE_MINUTES``) with the ward's
id and centre to ``--output``. No refresh tokens are stored. A citizen may report 10 issues a
day, so a second run on the same day takes new accounts: ``--first-index 500``.

It writes to the database in ``DATABASE_URL``. Run it only against a throwaway or staging
database: the accounts and the issues the test files are not removed afterwards. It refuses
production settings unless ``--staging`` says the target is a staging copy.

    DATABASE_URL=postgresql://... uv run python scripts/loadtest/seed_users.py \
        --users 500 --output scripts/loadtest/.tokens.json
"""

import argparse
import asyncio
import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sqlalchemy import select  # noqa: E402

from app.constants.enums import UserRole  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.core.database import AsyncSessionLocal  # noqa: E402
from app.core.security import create_access_token  # noqa: E402
from app.models.location_model import District, Taluka, Ward  # noqa: E402
from app.models.user_model import User  # noqa: E402

LOAD_TEST_PLACE_NAME = "Load Test"
LOAD_TEST_NAME_PREFIX = "loadtest-"
# Ahmedabad: any real city centre works; the coordinates only need to be valid.
WARD_CENTRE_LATITUDE = 23.0225
WARD_CENTRE_LONGITUDE = 72.5714
# Numbers no real subscriber has: +91 then 55 and an eight-digit index.
PHONE_PREFIX = "+9155"


async def _load_test_ward(session) -> Ward:
    ward = await session.scalar(select(Ward).where(Ward.name == LOAD_TEST_PLACE_NAME))
    if ward is not None:
        return ward
    district = District(id=uuid.uuid4(), name=LOAD_TEST_PLACE_NAME, state_name="Gujarat")
    taluka = Taluka(id=uuid.uuid4(), name=LOAD_TEST_PLACE_NAME, district_id=district.id)
    ward = Ward(
        id=uuid.uuid4(),
        name=LOAD_TEST_PLACE_NAME,
        ward_number=1,
        taluka_id=taluka.id,
        centroid_lat=WARD_CENTRE_LATITUDE,
        centroid_lon=WARD_CENTRE_LONGITUDE,
    )
    session.add_all([district, taluka, ward])
    await session.flush()
    return ward


async def _load_test_citizen(session, index: int, ward: Ward) -> User:
    phone = f"{PHONE_PREFIX}{index:08d}"
    user = await session.scalar(select(User).where(User.phone == phone))
    if user is not None:
        return user
    user = User(
        id=uuid.uuid4(),
        phone=phone,
        name=f"{LOAD_TEST_NAME_PREFIX}{index}",
        role=UserRole.CITIZEN,
        is_active=True,
        language="en",
        ward=ward.name,
        ward_id=ward.id,
    )
    session.add(user)
    return user


async def seed(first_index: int, user_count: int, output: Path) -> None:
    async with AsyncSessionLocal() as session:
        ward = await _load_test_ward(session)
        indexes = range(first_index, first_index + user_count)
        users = [await _load_test_citizen(session, index, ward) for index in indexes]
        await session.commit()
        tokens = [create_access_token({"sub": str(user.id)}) for user in users]
        ward_details = {
            "ward_id": str(ward.id),
            "latitude": ward.centroid_lat,
            "longitude": ward.centroid_lon,
        }
    output.write_text(json.dumps({**ward_details, "tokens": tokens}))
    output.chmod(0o600)
    print(f"{len(tokens)} load-test citizens ready; tokens written to {output}")  # noqa: T201


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--users", type=int, default=20, help="How many citizens (default 20)")
    parser.add_argument(
        "--first-index", type=int, default=0, help="Number of the first account (default 0)"
    )
    parser.add_argument("--output", type=Path, required=True, help="Where to write the tokens")
    parser.add_argument(
        "--staging",
        action="store_true",
        help="Allow ENVIRONMENT=production settings: the target is a staging copy",
    )
    arguments = parser.parse_args()
    if settings.is_production and not arguments.staging:
        parser.error("refusing production settings without --staging")
    if arguments.users < 1 or arguments.first_index < 0:
        parser.error("--users must be at least 1 and --first-index at least 0")
    asyncio.run(seed(arguments.first_index, arguments.users, arguments.output))


if __name__ == "__main__":
    main()

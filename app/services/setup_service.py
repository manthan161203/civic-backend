"""First-run setup: the one unauthenticated way to create a super admin.

- Closed for good once any super admin exists, active or not.
- In production the caller must send ``X-Setup-Token`` matching ``SETUP_TOKEN``.
- An advisory lock makes parallel requests take turns; two used to be able to create two
  super admins.
- The phone is normalised as sign-in does it. A bare 10-digit number was stored as typed,
  so the first admin could never sign in.
"""

import secrets
import uuid
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import UserRole
from app.core.config import settings
from app.core.database import flush_or_conflict
from app.core.exceptions import ConflictError, ForbiddenError
from app.core.logger import get_logger
from app.models.user_model import User
from app.repositories.user_repository import UserRepository
from app.schemas.auth_schemas import UserResponse
from app.schemas.setup_schemas import AdminSetupRequest, SetupStatusResponse
from app.services.auth_service import normalize_phone

logger = get_logger(__name__)

SETUP_UNAVAILABLE = "Setup is not available."


async def get_status(session: AsyncSession) -> SetupStatusResponse:
    return SetupStatusResponse(
        setup_required=not await UserRepository(session).has_any_super_admin()
    )


def _check_setup_token(provided: Optional[str]) -> None:
    """Production only: between migrating and the first admin, this is an open door."""
    if not settings.is_production:
        return
    expected = settings.SETUP_TOKEN
    if not expected:
        logger.error("SETUP_TOKEN is not configured; refusing unauthenticated setup")
        raise ForbiddenError(SETUP_UNAVAILABLE)
    # compare_digest, so the time taken does not reveal how much of the secret matched.
    if not provided or not secrets.compare_digest(provided, expected):
        logger.warning("First-admin setup called with a missing or wrong setup token")
        raise ForbiddenError(SETUP_UNAVAILABLE)


async def create_first_admin(
    session: AsyncSession, request: AdminSetupRequest, setup_token: Optional[str]
) -> UserResponse:
    _check_setup_token(setup_token)
    users = UserRepository(session)
    await users.lock_first_admin_setup()
    if await users.has_any_super_admin():
        logger.warning("First-admin setup called after an admin exists; refused")
        raise ForbiddenError("Setup already completed. An admin account already exists.")
    phone = normalize_phone(request.phone)
    if await users.is_phone_taken(phone):
        raise ConflictError("Phone number is already registered.")
    admin = User(
        id=uuid.uuid4(),
        phone=phone,
        name=request.name,
        ward=request.ward,
        language=request.language,
        role=UserRole.ADMIN,
        is_active=True,
    )
    session.add(admin)
    await flush_or_conflict(session, "Phone number is already registered.")
    await session.refresh(admin)
    response = UserResponse.model_validate(admin)
    await session.commit()
    logger.info("First admin account created: %s", admin.id)
    return response

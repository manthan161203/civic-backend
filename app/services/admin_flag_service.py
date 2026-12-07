"""Moderation of flags: the reports citizens made about issues and comments.

- An admin sees and reviews only flags on live issues in their area (override grants
  included); a flag outside it reads as not found. A comment flag names its issue, so it is
  scoped the same way.
- An unknown status filter is a 422; it was a 500.
"""

import uuid
from typing import Literal, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import FlagStatus
from app.core.exceptions import ResourceNotFoundError
from app.core.logger import get_logger
from app.core.pagination import PageParams, build_page
from app.models.user_model import User
from app.repositories.flag_repository import FlagRepository
from app.schemas.admin_flag_schemas import AdminFlagResponse
from app.schemas.api_response_schemas import PageResponse

logger = get_logger(__name__)


async def list_flags(
    session: AsyncSession, admin: User, status: Optional[FlagStatus], page: PageParams
) -> PageResponse[AdminFlagResponse]:
    repository = FlagRepository(session)
    flags, total = await repository.list_page(
        repository.select_in_scope(admin, status), offset=page.offset, limit=page.size
    )
    return build_page([AdminFlagResponse.model_validate(flag) for flag in flags], total, page)


async def review_flag(
    session: AsyncSession,
    admin: User,
    flag_id: uuid.UUID,
    status: Literal["reviewed", "dismissed"],
) -> AdminFlagResponse:
    flag = await FlagRepository(session).find_in_scope_for_update(admin, flag_id)
    if flag is None:
        raise ResourceNotFoundError("Flag", flag_id)
    flag.status = FlagStatus(status)
    response = AdminFlagResponse.model_validate(flag)
    await session.commit()
    logger.info("Admin %s marked flag %s %s", admin.id, flag_id, status)
    return response

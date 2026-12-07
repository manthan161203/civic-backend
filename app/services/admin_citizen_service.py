"""Citizens as an admin manages them, inside the admin's area.

Deactivating a citizen ends every session and stops pushes (``end_all_sessions``); it used
to switch the flag alone, so the citizen stayed signed in until their tokens ran out.
Issue counts are over live issues, and "resolved" includes closed, as on every board.
"""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ResourceNotFoundError
from app.core.logger import get_logger
from app.core.pagination import PageParams, build_page
from app.models.user_model import User
from app.repositories.admin_citizen_repository import AdminCitizenRepository
from app.schemas.admin_citizen_schemas import (
    AccountActiveResponse,
    CitizenIssueStats,
    CitizenProfileResponse,
    CitizenSummaryResponse,
)
from app.schemas.api_response_schemas import PageResponse
from app.services.token_service import end_all_sessions

logger = get_logger(__name__)


def _summary(citizen: User, reported: int) -> CitizenSummaryResponse:
    return CitizenSummaryResponse(
        id=citizen.id,
        name=citizen.name,
        phone=citizen.phone,
        email=citizen.email,
        ward=citizen.ward,
        language=citizen.language,
        is_active=citizen.is_active,
        google_linked=citizen.google_id is not None,
        aadhar_verified=citizen.aadhar_verified,
        total_issues_reported=reported,
        created_at=citizen.created_at,
    )


async def _get_citizen(
    session: AsyncSession, citizen_id: uuid.UUID, admin: User, *, for_update: bool = False
) -> User:
    citizen = await AdminCitizenRepository(session).find_in_scope(
        citizen_id, admin, for_update=for_update
    )
    if citizen is None:
        raise ResourceNotFoundError("Citizen", citizen_id)
    return citizen


async def list_citizens(
    session: AsyncSession,
    admin: User,
    page: PageParams,
    *,
    ward: str | None = None,
    search: str | None = None,
) -> PageResponse[CitizenSummaryResponse]:
    repository = AdminCitizenRepository(session)
    citizens, total = await repository.list_page(
        repository.select_citizens(admin, ward=ward, search=search),
        offset=page.offset,
        limit=page.size,
    )
    reported = await repository.count_reported([citizen.id for citizen in citizens])
    return build_page(
        [_summary(citizen, reported.get(citizen.id, 0)) for citizen in citizens], total, page
    )


async def get_citizen(
    session: AsyncSession, admin: User, citizen_id: uuid.UUID
) -> CitizenProfileResponse:
    citizen = await _get_citizen(session, citizen_id, admin)
    reported, finished, still_open = await AdminCitizenRepository(session).count_issue_stats(
        citizen_id
    )
    summary = _summary(citizen, reported).model_dump(exclude={"total_issues_reported"})
    return CitizenProfileResponse(
        **summary,
        stats=CitizenIssueStats(
            total_reported=reported, total_resolved=finished, total_open=still_open
        ),
    )


async def deactivate_citizen(
    session: AsyncSession, admin: User, citizen_id: uuid.UUID
) -> AccountActiveResponse:
    citizen = await _get_citizen(session, citizen_id, admin, for_update=True)
    citizen.is_active = False
    await end_all_sessions(session, citizen.id)
    await session.commit()
    logger.info("Admin %s deactivated citizen %s", admin.id, citizen_id)
    return AccountActiveResponse(id=citizen.id, is_active=False)


async def reactivate_citizen(
    session: AsyncSession, admin: User, citizen_id: uuid.UUID
) -> AccountActiveResponse:
    citizen = await _get_citizen(session, citizen_id, admin, for_update=True)
    citizen.is_active = True
    await session.commit()
    logger.info("Admin %s reactivated citizen %s", admin.id, citizen_id)
    return AccountActiveResponse(id=citizen.id, is_active=True)

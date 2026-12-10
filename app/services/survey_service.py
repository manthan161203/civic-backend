"""Satisfaction surveys: the reporter rates a resolved issue once.

- Only the reporter answers, once per issue (a repeat is a 409; check-then-insert used to
  answer a parallel repeat with a 500). The super admin could answer for anyone before.
- The survey is read by its reporter, the issue's assigned worker, and admins inside the
  issue's scope; anyone else is told there is none.
- Admins get totals over a period and a paginated list without the citizen's id; the
  legacy stats returned every survey in the state with the citizen's id.
"""

import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import ADMIN_ROLES, IssueStatus, UserRole
from app.core.exceptions import (
    AuthorizationError,
    ConflictError,
    InvalidRequestError,
    ResourceNotFoundError,
)
from app.core.pagination import PageParams, build_page
from app.core.time import now_utc
from app.models.user_model import User
from app.repositories.issue_repository import IssueRepository
from app.repositories.survey_repository import SurveyRepository
from app.schemas.api_response_schemas import PageResponse
from app.schemas.survey_schemas import SurveyCreateRequest, SurveyResponse, SurveyStatsResponse

FINISHED_STATUSES = (IssueStatus.RESOLVED, IssueStatus.CLOSED)


@dataclass(frozen=True)
class SurveyFilters:
    speed_rating: Optional[int] = None
    is_fully_resolved: Optional[bool] = None
    search_text: Optional[str] = None


async def submit_survey(
    session: AsyncSession, issue_id: uuid.UUID, user: User, request: SurveyCreateRequest
) -> SurveyResponse:
    issue = await IssueRepository(session).find_live(issue_id)
    if issue is None:
        raise ResourceNotFoundError("Issue", issue_id)
    if issue.reporter_id != user.id:
        raise AuthorizationError("answer the survey for", "an issue you did not report")
    if issue.status not in FINISHED_STATUSES:
        raise InvalidRequestError("A survey can be answered only once the issue is resolved")
    survey = await SurveyRepository(session).insert_if_absent(
        issue_id=issue_id, citizen_id=user.id, **request.model_dump()
    )
    if survey is None:
        raise ConflictError("A survey was already submitted for this issue")
    response = SurveyResponse.model_validate(survey)
    await session.commit()
    return response


async def get_survey(session: AsyncSession, issue_id: uuid.UUID, user: User) -> SurveyResponse:
    survey = await SurveyRepository(session).find_for_issue(issue_id)
    issue = await IssueRepository(session).find_readable(issue_id, user) if survey else None
    if survey is None or issue is None:
        raise ResourceNotFoundError("Survey", issue_id)
    if user.role == UserRole.CITIZEN:
        may_read = issue.reporter_id == user.id
    elif user.role == UserRole.WORKER:
        may_read = issue.assigned_worker_id == user.id
    else:
        may_read = user.role in ADMIN_ROLES
    if not may_read:
        # Not found rather than forbidden: saying a survey exists is itself the leak.
        raise ResourceNotFoundError("Survey", issue_id)
    return SurveyResponse.model_validate(survey)


async def list_mine(
    session: AsyncSession, user: User, page: PageParams
) -> PageResponse[SurveyResponse]:
    repository = SurveyRepository(session)
    surveys, total = await repository.list_page(
        repository.select_by_citizen(user.id), offset=page.offset, limit=page.size
    )
    return build_page([SurveyResponse.model_validate(survey) for survey in surveys], total, page)


async def calculate_stats(
    session: AsyncSession, admin: User, period_days: int
) -> SurveyStatsResponse:
    since = now_utc() - timedelta(days=period_days)
    totals = await SurveyRepository(session).calculate_stats(admin, since)
    return SurveyStatsResponse(period_days=period_days, **totals)


async def list_in_scope(
    session: AsyncSession,
    admin: User,
    period_days: int,
    page: PageParams,
    filters: SurveyFilters = SurveyFilters(),
) -> PageResponse[SurveyResponse]:
    repository = SurveyRepository(session)
    since = now_utc() - timedelta(days=period_days)
    statement = repository.select_in_scope(
        admin,
        since,
        speed_rating=filters.speed_rating,
        is_fully_resolved=filters.is_fully_resolved,
        search_text=filters.search_text,
    )
    surveys, total = await repository.list_page(statement, offset=page.offset, limit=page.size)
    return build_page([SurveyResponse.model_validate(survey) for survey in surveys], total, page)

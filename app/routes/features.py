"""
Feature Routes — Upvotes, Flags, Search, Availability, Shifts, Subscriptions
=============================================================================
New citizen and worker feature endpoints:

Citizens:
  POST   /issues/{id}/upvote          — upvote an issue
  DELETE /issues/{id}/upvote          — remove upvote
  POST   /issues/{id}/flag            — flag an issue/comment
  GET    /issues/search               — full-text keyword search
  GET    /me/subscriptions            — list ward subscriptions
  POST   /me/subscriptions            — subscribe to a ward
  DELETE /me/subscriptions/{ward_id}  — unsubscribe from a ward

Workers:
  PUT    /workers/availability        — toggle availability (accepting tasks)
  GET    /workers/shifts              — list my shifts
  POST   /workers/shifts              — create/update a shift
  DELETE /workers/shifts/{day}        — remove a shift day

Public:
  GET    /announcements               — list active announcements for a ward/taluka/district
"""

import uuid
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import FlagReason, IssuePriority, IssueStatus, UserRole
from app.core.database import get_async_session
from app.core.deps import (
    get_current_user_async,
    require_role_async,
)
from app.core.pagination import PageParams
from app.core.logger import get_logger
from app.services.utils import (
    validate_issue_status_filter,
)
from app.models.user_model import User
from app.core.exceptions import ConflictError, ResourceNotFoundError
from app.schemas.issue_feedback_schemas import FlagCreateRequest
from app.schemas.worker_schemas import (
    WorkerAvailabilityRequest,
    WorkerShiftRequest,
    WorkerShiftResponse,
)
from app.schemas.ward_subscription_schemas import WardSubscriptionResponse
from app.services import (
    announcement_service,
    flag_service,
    issue_query_service,
    vote_service,
    ward_subscription_service,
    worker_service,
)
from app.services.issue_query_service import IssueFilters

logger = get_logger("features")

router = APIRouter(tags=["Features"])


# ── Issue upvotes and flags (adapters over vote_service and flag_service) ─────


class UpvoteCountResponse(BaseModel):
    issue_id: str
    upvote_count: int


class FlagRequest(BaseModel):
    """Request body for flagging an issue or comment."""

    reason: str = Field(..., description="spam | inappropriate | duplicate | false_report | other")
    details: Optional[str] = Field(None, max_length=1000, description="Optional additional details")
    comment_id: Optional[uuid.UUID] = Field(
        None, description="Set to flag a comment instead of the issue"
    )


class FlagSubmittedResponse(BaseModel):
    id: str
    status: str
    message: str


@router.post(
    "/issues/{issue_id}/upvote",
    response_model=UpvoteCountResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Legacy: use PUT /api/v1/issues/{issue_id}/upvote",
    responses={404: {"description": "Issue not found"}, 409: {"description": "Already upvoted"}},
)
async def upvote_issue(
    issue_id: uuid.UUID,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> UpvoteCountResponse:
    change = await vote_service.add_upvote(session, issue_id, current_user)
    if not change.is_changed:
        raise ConflictError("You have already upvoted this issue")
    return UpvoteCountResponse(issue_id=str(issue_id), upvote_count=change.state.upvote_count)


@router.delete(
    "/issues/{issue_id}/upvote",
    response_model=UpvoteCountResponse,
    summary="Legacy: use DELETE /api/v1/issues/{issue_id}/upvote",
    responses={404: {"description": "Issue or vote not found"}},
)
async def remove_upvote(
    issue_id: uuid.UUID,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> UpvoteCountResponse:
    change = await vote_service.remove_upvote(session, issue_id, current_user)
    if not change.is_changed:
        raise ResourceNotFoundError("Vote", issue_id)
    return UpvoteCountResponse(issue_id=str(issue_id), upvote_count=change.state.upvote_count)


@router.post(
    "/issues/{issue_id}/flag",
    response_model=FlagSubmittedResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Legacy: use POST /api/v1/issues/{issue_id}/flags",
    responses={
        400: {"description": "Unknown reason"},
        404: {"description": "Issue or comment not found"},
        409: {"description": "Already reported"},
    },
)
async def flag_issue(
    issue_id: uuid.UUID,
    body: FlagRequest,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> FlagSubmittedResponse:
    if body.reason not in set(FlagReason):
        raise HTTPException(
            status_code=400, detail=f"reason must be one of: {', '.join(FlagReason)}"
        )
    flag = await flag_service.create_flag(
        session,
        issue_id,
        current_user,
        FlagCreateRequest(
            reason=FlagReason(body.reason), details=body.details, comment_id=body.comment_id
        ),
    )
    return FlagSubmittedResponse(
        id=str(flag.id), status=flag.status, message="Report submitted. Our team will review it."
    )


# ── Issue search ──────────────────────────────────────────────────────────────


@router.get("/issues/search", summary="Legacy: use GET /api/v1/issues/search")
async def search_issues(
    q: str = Query(..., min_length=2, max_length=200, description="Search keyword"),
    issue_type: Optional[str] = Query(None),
    status_filter: Optional[str] = Query(None, alias="status"),
    ward: Optional[str] = Query(None),
    priority: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    """Keyword search over description, address and ward, within what the caller may list."""
    validate_issue_status_filter(status_filter)
    filters = IssueFilters(
        status=IssueStatus(status_filter) if status_filter else None,
        priority=IssuePriority(priority)
        if priority is not None and priority in set(IssuePriority)
        else None,
        issue_type=issue_type,
        ward=ward,
    )
    results = await issue_query_service.search_issues(
        session, current_user, q, filters, PageParams(page=page, size=size)
    )
    return {
        "query": q,
        "total": results.total,
        "page": results.page,
        "size": results.size,
        "items": [item.model_dump(mode="json") for item in results.items],
    }


# ── Worker availability and shifts (adapters over worker_service) ────────────


class AvailabilityUpdate(BaseModel):
    is_available: bool = Field(
        ..., description="True = accepting new assignments, False = unavailable"
    )


class AvailabilityResponse(BaseModel):
    worker_id: str
    is_available: bool
    is_online: bool


class ShiftUpsert(WorkerShiftRequest):
    """The legacy body names the day; ``PUT /api/v1/workers/me/shifts/{day}`` puts it in the path."""

    day_of_week: int = Field(..., ge=0, le=6, description="0=Monday … 6=Sunday")


@router.put(
    "/workers/availability",
    response_model=AvailabilityResponse,
    summary="Legacy: use PUT /api/v1/workers/me/availability",
)
async def update_availability(
    body: AvailabilityUpdate,
    current_user: User = Depends(require_role_async(UserRole.WORKER)),
    session: AsyncSession = Depends(get_async_session),
) -> AvailabilityResponse:
    availability = await worker_service.update_availability(
        session, current_user, WorkerAvailabilityRequest(is_available=body.is_available)
    )
    return AvailabilityResponse(
        worker_id=str(availability.worker_id),
        is_available=availability.is_available,
        is_online=availability.is_online,
    )


@router.get(
    "/workers/shifts",
    response_model=list[WorkerShiftResponse],
    summary="Legacy: use GET /api/v1/workers/me/shifts",
)
async def list_shifts(
    current_user: User = Depends(require_role_async(UserRole.WORKER)),
    session: AsyncSession = Depends(get_async_session),
) -> list[WorkerShiftResponse]:
    return await worker_service.list_shifts(session, current_user)


@router.post(
    "/workers/shifts",
    response_model=WorkerShiftResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Legacy: use PUT /api/v1/workers/me/shifts/{day_of_week}",
)
async def upsert_shift(
    body: ShiftUpsert,
    current_user: User = Depends(require_role_async(UserRole.WORKER)),
    session: AsyncSession = Depends(get_async_session),
) -> WorkerShiftResponse:
    return await worker_service.set_shift(session, current_user, body.day_of_week, body)


@router.delete(
    "/workers/shifts/{day_of_week}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Legacy: use DELETE /api/v1/workers/me/shifts/{day_of_week}",
)
async def delete_shift(
    day_of_week: int = Path(..., ge=0, le=6),
    current_user: User = Depends(require_role_async(UserRole.WORKER)),
    session: AsyncSession = Depends(get_async_session),
) -> None:
    await worker_service.delete_shift(session, current_user, day_of_week)


# ── Ward subscriptions and announcements (adapters) ──────────────────────────


class SubscribeRequest(BaseModel):
    ward_id: uuid.UUID = Field(..., description="UUID of the ward to subscribe to")


class SubscribedResponse(BaseModel):
    ward_id: str
    ward_name: Optional[str] = None
    message: str


@router.get(
    "/me/subscriptions",
    response_model=list[WardSubscriptionResponse],
    summary="Legacy: use GET /api/v1/me/ward-subscriptions",
)
async def list_subscriptions(
    current_user: User = Depends(require_role_async(UserRole.CITIZEN)),
    session: AsyncSession = Depends(get_async_session),
) -> list[WardSubscriptionResponse]:
    return await ward_subscription_service.list_subscriptions(session, current_user)


@router.post(
    "/me/subscriptions",
    response_model=SubscribedResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Legacy: use PUT /api/v1/me/ward-subscriptions/{ward_id}",
    responses={
        400: {"description": "Subscription limit reached"},
        404: {"description": "Ward not found"},
        409: {"description": "Already subscribed"},
    },
)
async def subscribe_to_ward(
    body: SubscribeRequest,
    current_user: User = Depends(require_role_async(UserRole.CITIZEN)),
    session: AsyncSession = Depends(get_async_session),
) -> SubscribedResponse:
    subscription, is_new = await ward_subscription_service.subscribe(
        session, current_user, body.ward_id
    )
    if not is_new:
        raise ConflictError("Already subscribed to this ward")
    return SubscribedResponse(
        ward_id=str(subscription.ward_id),
        ward_name=subscription.ward_name,
        message="Subscribed successfully",
    )


@router.delete(
    "/me/subscriptions/{ward_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Legacy: use DELETE /api/v1/me/ward-subscriptions/{ward_id}",
)
async def unsubscribe_from_ward(
    ward_id: uuid.UUID,
    current_user: User = Depends(require_role_async(UserRole.CITIZEN)),
    session: AsyncSession = Depends(get_async_session),
) -> None:
    await ward_subscription_service.unsubscribe(session, current_user, ward_id)


@router.get("/announcements", summary="Legacy: use GET /api/v1/announcements")
async def list_public_announcements(
    ward_id: Optional[uuid.UUID] = Query(None, description="Filter by ward UUID"),
    taluka_id: Optional[uuid.UUID] = Query(None, description="Filter by taluka UUID"),
    district_id: Optional[uuid.UUID] = Query(None, description="Filter by district UUID"),
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> dict:
    """The old page shape; each item now also carries its place and ``ward_name``."""
    announcements = await announcement_service.list_for_reader(
        session,
        current_user,
        PageParams(page=page, size=size),
        ward_id=ward_id,
        taluka_id=taluka_id,
        district_id=district_id,
    )
    return {
        "total": announcements.total,
        "page": announcements.page,
        "size": announcements.size,
        "items": [item.model_dump(mode="json") for item in announcements.items],
    }

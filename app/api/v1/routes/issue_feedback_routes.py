"""``/api/v1/issues/{issue_id}/upvote``, ``/bookmark`` and ``/flags``: a reader's feedback.

Upvote and bookmark are PUT to set and DELETE to clear, and both answer with the state
afterwards, so a repeated request is harmless.
"""

import uuid
from typing import Any

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_async_session
from app.core.deps import get_current_user_async
from app.models.user_model import User
from app.schemas.api_response_schemas import ApiResponse
from app.schemas.issue_feedback_schemas import (
    BookmarkStateResponse,
    FlagCreateRequest,
    FlagResponse,
    UpvoteStateResponse,
)
from app.services import bookmark_service, flag_service, vote_service

router = APIRouter(prefix="/issues", tags=["Issue feedback"])

READ_ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"description": "Not signed in"},
    403: {"description": "A worker may open only the issues assigned to them"},
    404: {"description": "The issue does not exist, is deleted, or is outside the admin's scope"},
}


@router.put(
    "/{issue_id}/upvote",
    response_model=ApiResponse[UpvoteStateResponse],
    summary="Upvote an issue; a repeat changes nothing",
    responses=READ_ERRORS,
)
async def upvote_issue(
    issue_id: uuid.UUID,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[UpvoteStateResponse]:
    change = await vote_service.add_upvote(session, issue_id, current_user)
    return ApiResponse(data=change.state)


@router.delete(
    "/{issue_id}/upvote",
    response_model=ApiResponse[UpvoteStateResponse],
    summary="Take back an upvote; nothing to take back changes nothing",
    responses=READ_ERRORS,
)
async def remove_issue_upvote(
    issue_id: uuid.UUID,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[UpvoteStateResponse]:
    change = await vote_service.remove_upvote(session, issue_id, current_user)
    return ApiResponse(data=change.state)


@router.put(
    "/{issue_id}/bookmark",
    response_model=ApiResponse[BookmarkStateResponse],
    summary="Bookmark an issue; a repeat changes nothing",
    responses=READ_ERRORS,
)
async def bookmark_issue(
    issue_id: uuid.UUID,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[BookmarkStateResponse]:
    await bookmark_service.add_bookmark(session, issue_id, current_user)
    return ApiResponse(data=BookmarkStateResponse(issue_id=issue_id, user_bookmarked=True))


@router.delete(
    "/{issue_id}/bookmark",
    response_model=ApiResponse[BookmarkStateResponse],
    summary="Remove a bookmark; nothing to remove changes nothing",
    responses={401: {"description": "Not signed in"}},
)
async def remove_issue_bookmark(
    issue_id: uuid.UUID,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[BookmarkStateResponse]:
    await bookmark_service.remove_bookmark(session, issue_id, current_user)
    return ApiResponse(data=BookmarkStateResponse(issue_id=issue_id, user_bookmarked=False))


@router.post(
    "/{issue_id}/flags",
    response_model=ApiResponse[FlagResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Report an issue, or one of its comments, for moderation",
    responses={
        **READ_ERRORS,
        404: {"description": "The issue, or the comment on it, is not one the caller can see"},
        409: {"description": "The caller already reported this issue or comment"},
        422: {"description": "Unknown reason or details too long"},
    },
)
async def flag_issue(
    issue_id: uuid.UUID,
    body: FlagCreateRequest,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[FlagResponse]:
    flag = await flag_service.create_flag(session, issue_id, current_user, body)
    return ApiResponse(data=flag, message="Report submitted. Our team will review it.")

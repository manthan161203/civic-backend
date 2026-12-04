"""``/api/v1/issues/{issue_id}/comments``: an issue's comment thread."""

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_async_session
from app.core.deps import get_current_user_async
from app.models.user_model import User
from app.schemas.api_response_schemas import ApiResponse
from app.schemas.issue_schemas import IssueCommentCreate, IssueCommentResponse
from app.services import comment_service

router = APIRouter(prefix="/issues", tags=["Issue comments"])

READ_ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"description": "Not signed in"},
    403: {"description": "A worker may open only the issues assigned to them"},
    404: {"description": "The issue does not exist, is deleted, or is outside the admin's scope"},
}


@router.get(
    "/{issue_id}/comments",
    response_model=ApiResponse[list[IssueCommentResponse]],
    summary="The issue's comments, with replies nested; internal notes only for staff",
    responses=READ_ERRORS,
)
async def list_issue_comments(
    issue_id: uuid.UUID,
    limit: int = Query(
        comment_service.MAX_COMMENTS_RETURNED, ge=1, le=comment_service.MAX_COMMENTS_RETURNED
    ),
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[list[IssueCommentResponse]]:
    comments = await comment_service.list_comments(session, issue_id, current_user, limit=limit)
    return ApiResponse(data=comments)


@router.post(
    "/{issue_id}/comments",
    response_model=ApiResponse[IssueCommentResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Comment on an issue anyone may open; only staff may mark a note internal",
    responses={
        **READ_ERRORS,
        422: {"description": "The text is empty or the reply nests too deeply"},
    },
)
async def add_issue_comment(
    issue_id: uuid.UUID,
    body: IssueCommentCreate,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[IssueCommentResponse]:
    comment = await comment_service.add_comment(session, issue_id, current_user, body)
    return ApiResponse(data=comment, message="Comment added")


@router.delete(
    "/{issue_id}/comments/{comment_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a comment: its author, or an admin who may open the issue",
    responses={**READ_ERRORS, 403: {"description": "Not the author and not an admin"}},
)
async def delete_issue_comment(
    issue_id: uuid.UUID,
    comment_id: uuid.UUID,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> None:
    await comment_service.delete_comment(session, issue_id, comment_id, current_user)

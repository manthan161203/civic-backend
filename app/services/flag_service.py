"""Flags: a reader reports an issue, or one of its comments they can see, for moderation.

Every flag names its issue, so the scoped moderation list shows comment flags too, and a
reader flags each issue or comment once (unique partial indexes; a repeat is a 409).
"""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError, ResourceNotFoundError
from app.models.user_model import User
from app.repositories.comment_repository import CommentRepository
from app.repositories.flag_repository import FlagRepository
from app.schemas.issue_feedback_schemas import FlagCreateRequest, FlagResponse
from app.services.issue_access_service import can_read_internal_comments
from app.services.issue_query_service import get_readable_issue


async def create_flag(
    session: AsyncSession, issue_id: uuid.UUID, user: User, request: FlagCreateRequest
) -> FlagResponse:
    await get_readable_issue(session, issue_id, user)
    if request.comment_id is not None:
        comment = await CommentRepository(session).find_on_issue(request.comment_id, issue_id)
        if comment is None or (comment.is_internal and not can_read_internal_comments(user)):
            raise ResourceNotFoundError("Comment", request.comment_id)
    flag = await FlagRepository(session).insert_if_absent(
        reporter_id=user.id,
        issue_id=issue_id,
        comment_id=request.comment_id,
        reason=request.reason,
        details=request.details,
    )
    if flag is None:
        raise ConflictError("You have already reported this")
    response = FlagResponse.model_validate(flag)
    await session.commit()
    return response

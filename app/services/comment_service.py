"""Issue comments: who reads and writes them, and the reply tree.

- Anyone who may open the issue (``issue_query_service.get_readable_issue``) reads its
  comments and may post: every citizen for any issue (decided 2026-12-04), a worker for
  the issues assigned to them, an admin inside their scope. A deleted issue has none.
- Internal notes are for staff (``can_read_internal_comments``); a citizen's comment is
  always public. Citizens see workers' public comments, which they are notified about.
- A comment is deleted by its author, or by an admin who may open the issue.
- Services add staff notes of their own (``add_staff_note``): always internal.
"""

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Optional, cast

from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import ADMIN_ROLES, UserRole
from app.core.exceptions import AuthorizationError, ResourceNotFoundError, ValidationError
from app.core.sanitize import sanitize_comment
from app.models.issue_comment_model import IssueComment
from app.models.user_model import User
from app.repositories.comment_repository import CommentRepository
from app.schemas.issue_schemas import (
    IssueCommentAuthor,
    IssueCommentCreate,
    IssueCommentResponse,
)
from app.services.issue_access_service import can_read_internal_comments
from app.services.issue_command_service import notify_about_issue
from app.services.issue_query_service import get_readable_issue

# A reply may sit at most this many levels below a top-level comment.
MAX_REPLY_DEPTH = 5
MAX_COMMENTS_RETURNED = 200


def _to_response(comment: IssueComment) -> IssueCommentResponse:
    """One comment without its replies. Built field by field: validating the model itself
    would read its lazy ``replies`` relationship, which an async session cannot load."""
    return IssueCommentResponse.model_validate(
        {
            "id": comment.id,
            "issue_id": comment.issue_id,
            "author_id": comment.author_id,
            "parent_id": comment.parent_id,
            "body": comment.body,
            "is_internal": comment.is_internal,
            "created_at": comment.created_at,
            "author": (
                IssueCommentAuthor.model_validate(comment.author) if comment.author else None
            ),
            "replies": [],
        }
    )


def _build_tree(comments: Sequence[IssueComment]) -> list[IssueCommentResponse]:
    """Top-level comments with their replies nested, oldest first."""
    responses = {comment.id: _to_response(comment) for comment in comments}
    top_level: list[IssueCommentResponse] = []
    for comment in comments:
        response = responses[comment.id]
        if comment.parent_id is None:
            top_level.append(response)
        elif comment.parent_id in responses:
            responses[comment.parent_id].replies.append(response)
    return top_level


async def list_comments(
    session: AsyncSession, issue_id: uuid.UUID, user: User, *, limit: int = MAX_COMMENTS_RETURNED
) -> list[IssueCommentResponse]:
    await get_readable_issue(session, issue_id, user)
    comments = await CommentRepository(session).list_for_issue(
        issue_id,
        include_internal=can_read_internal_comments(user),
        limit=min(limit, MAX_COMMENTS_RETURNED),
    )
    return _build_tree(comments)


async def _ensure_reply_depth(repository: CommentRepository, parent_id: uuid.UUID) -> None:
    """Refuse a reply that would sit deeper than MAX_REPLY_DEPTH levels."""
    depth = 1
    ancestor_id = await repository.find_parent_id(parent_id)
    while ancestor_id is not None:
        depth += 1
        if depth >= MAX_REPLY_DEPTH:
            raise ValidationError(
                "parent_id", f"replies may nest at most {MAX_REPLY_DEPTH} levels deep"
            )
        ancestor_id = await repository.find_parent_id(ancestor_id)


async def add_comment(
    session: AsyncSession,
    issue_id: uuid.UUID,
    user: User,
    request: IssueCommentCreate,
    *,
    written_at: Optional[datetime] = None,
) -> IssueCommentResponse:
    """``written_at`` dates a note written offline, so it sits where it belongs in the thread."""
    issue = await get_readable_issue(session, issue_id, user)
    repository = CommentRepository(session)
    parent = None
    if request.parent_id:
        parent = await repository.find_on_issue(request.parent_id, issue_id)
        if parent is None:
            raise ResourceNotFoundError("Comment", request.parent_id)
        await _ensure_reply_depth(repository, cast(uuid.UUID, parent.id))

    is_internal = request.is_internal and can_read_internal_comments(user)
    comment = IssueComment(
        issue_id=issue_id,
        author_id=user.id,
        body=request.body.strip(),
        parent_id=request.parent_id,
        is_internal=is_internal,
        **({"created_at": written_at} if written_at is not None else {}),
    )
    session.add(comment)
    await session.commit()
    await session.refresh(comment, ["author"])
    response = _to_response(comment)

    # Staff updates reach the reporter; replies reach the person replied to. Never oneself.
    is_staff_update = not is_internal and user.role != UserRole.CITIZEN
    if is_staff_update and issue.reporter_id and issue.reporter_id != user.id:
        await notify_about_issue(
            session,
            "comment notification",
            issue.reporter_id,
            "comment",
            issue_id,
            notification_type="status_update",
        )
    if parent is not None and parent.author_id != user.id and not is_internal:
        parent_author_id = cast(uuid.UUID, parent.author_id)
        await notify_about_issue(
            session,
            "reply notification",
            parent_author_id,
            "reply",
            issue_id,
            notification_type="status_update",
        )
    return response


def add_staff_note(
    session: AsyncSession, issue_id: uuid.UUID, author_id: uuid.UUID, body: str
) -> None:
    """Stage an internal note on the issue in the caller's transaction; the caller commits.

    For what workers and admins say to each other about a task (a reply to a block, a
    rejection reason). These went into ``resolution_notes``, which every citizen reads (B52).
    """
    session.add(
        IssueComment(
            issue_id=issue_id,
            author_id=author_id,
            body=sanitize_comment(body.strip()) or "",
            is_internal=True,
        )
    )


async def delete_comment(
    session: AsyncSession, issue_id: uuid.UUID, comment_id: uuid.UUID, user: User
) -> None:
    await get_readable_issue(session, issue_id, user)
    repository = CommentRepository(session)
    comment = await repository.find_on_issue(comment_id, issue_id)
    if comment is None:
        raise ResourceNotFoundError("Comment", comment_id)
    if comment.author_id != user.id and user.role not in ADMIN_ROLES:
        raise AuthorizationError("delete", "another person's comment")
    await session.delete(comment)
    await session.commit()

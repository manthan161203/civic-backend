"""Issue comments: async queries; the service commits."""

import uuid
from collections.abc import Sequence
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.models.issue_comment_model import IssueComment
from app.repositories.base_repository import BaseRepository


class CommentRepository(BaseRepository[IssueComment]):
    model = IssueComment

    async def list_for_issue(
        self, issue_id: uuid.UUID, *, include_internal: bool, limit: int
    ) -> Sequence[IssueComment]:
        """The issue's comments, oldest first, with their authors."""
        statement = (
            select(IssueComment)
            .where(IssueComment.issue_id == issue_id)
            .options(selectinload(IssueComment.author))
            .order_by(IssueComment.created_at)
            .limit(limit)
        )
        if not include_internal:
            statement = statement.where(IssueComment.is_internal.is_(False))
        return (await self.session.scalars(statement)).all()

    async def find_on_issue(
        self, comment_id: uuid.UUID, issue_id: uuid.UUID
    ) -> Optional[IssueComment]:
        return await self.session.scalar(
            select(IssueComment).where(
                IssueComment.id == comment_id, IssueComment.issue_id == issue_id
            )
        )

    async def find_parent_id(self, comment_id: uuid.UUID) -> Optional[uuid.UUID]:
        return await self.session.scalar(
            select(IssueComment.parent_id).where(IssueComment.id == comment_id)
        )

"""Text waiting for AI moderation, and the flags it raises. Never commits."""

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import Select, select, update
from sqlalchemy.dialects.postgresql import insert

from app.constants.enums import FlagStatus
from app.models.issue_comment_model import IssueComment
from app.models.issue_flag_model import IssueFlag
from app.models.issue_model import Issue
from app.repositories.base_repository import AnyRow, BaseRepository

AI_FLAG_SOURCE = "ai"


class ModerationRepository(BaseRepository[IssueFlag]):
    model = IssueFlag

    async def claim_comments(self, now: datetime, limit: int) -> Sequence[AnyRow]:
        """Mark up to ``limit`` unread comments read, oldest first; (id, issue id, body,
        is_internal) for each. SKIP LOCKED, so two jobs processes never take the same one."""
        waiting: Select[Any] = (
            select(IssueComment.id)
            .where(IssueComment.moderated_at.is_(None))
            .order_by(IssueComment.created_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        rows = await self.session.execute(
            update(IssueComment)
            .where(IssueComment.id.in_(waiting.scalar_subquery()))
            .values(moderated_at=now)
            .returning(
                IssueComment.id, IssueComment.issue_id, IssueComment.body, IssueComment.is_internal
            )
            .execution_options(synchronize_session=False)
        )
        return rows.all()

    async def claim_issues(self, now: datetime, limit: int) -> Sequence[AnyRow]:
        """The same for issue descriptions; (id, description) for each."""
        waiting = (
            select(Issue.id)
            .where(Issue.moderated_at.is_(None))
            .order_by(Issue.created_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        rows = await self.session.execute(
            update(Issue)
            .where(Issue.id.in_(waiting.scalar_subquery()))
            .values(moderated_at=now)
            .returning(Issue.id, Issue.description)
            .execution_options(synchronize_session=False)
        )
        return rows.all()

    async def release_comment(self, comment_id: uuid.UUID) -> None:
        """Leave the comment for the next pass: the model could not read it this time."""
        await self.session.execute(
            update(IssueComment).where(IssueComment.id == comment_id).values(moderated_at=None)
        )

    async def release_issue(self, issue_id: uuid.UUID) -> None:
        await self.session.execute(
            update(Issue).where(Issue.id == issue_id).values(moderated_at=None)
        )

    async def add_ai_flag(
        self,
        *,
        issue_id: uuid.UUID,
        comment_id: Optional[uuid.UUID],
        reason: str,
        details: str,
    ) -> None:
        """A pending flag with no reporter; nothing if AI already flagged this text."""
        await self.session.execute(
            insert(IssueFlag)
            .values(
                id=uuid.uuid4(),
                reporter_id=None,
                issue_id=issue_id,
                comment_id=comment_id,
                reason=reason,
                details=details,
                status=FlagStatus.PENDING,
                source=AI_FLAG_SOURCE,
            )
            .on_conflict_do_nothing()
        )

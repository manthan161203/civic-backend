"""Reports of an issue or a comment for moderation. Never commits."""

import uuid
from typing import Optional

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert

from app.constants.enums import FlagReason, FlagStatus
from app.models.issue_flag_model import IssueFlag
from app.repositories.base_repository import BaseRepository


class FlagRepository(BaseRepository[IssueFlag]):
    model = IssueFlag

    async def insert_if_absent(
        self,
        *,
        reporter_id: uuid.UUID,
        issue_id: uuid.UUID,
        comment_id: Optional[uuid.UUID],
        reason: FlagReason,
        details: Optional[str],
    ) -> Optional[IssueFlag]:
        """The new flag, or None when this reader already flagged the issue or comment."""
        statement = insert(IssueFlag).values(
            id=uuid.uuid4(),
            reporter_id=reporter_id,
            issue_id=issue_id,
            comment_id=comment_id,
            reason=reason,
            details=details,
            status=FlagStatus.PENDING,
        )
        if comment_id is None:
            statement = statement.on_conflict_do_nothing(
                index_elements=["reporter_id", "issue_id"],
                index_where=text("comment_id IS NULL"),
            )
        else:
            statement = statement.on_conflict_do_nothing(
                index_elements=["reporter_id", "comment_id"],
                index_where=text("comment_id IS NOT NULL"),
            )
        return await self.session.scalar(statement.returning(IssueFlag))

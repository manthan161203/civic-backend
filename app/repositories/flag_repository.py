"""Reports of an issue or a comment for moderation. Never commits."""

import uuid
from typing import Optional

from typing import Any

from sqlalchemy import Select, select, text
from sqlalchemy.dialects.postgresql import insert

from app.constants.enums import FlagReason, FlagStatus
from app.models.issue_flag_model import IssueFlag
from app.models.issue_model import Issue
from app.models.user_model import User
from app.repositories.base_repository import BaseRepository
from app.services.issue_access_service import restrict_to_listable_issues


def _on_issues_in_scope(admin: User) -> Any:
    """Flags on live issues in the admin's area; a comment flag names its issue too."""
    return IssueFlag.issue_id.in_(
        restrict_to_listable_issues(select(Issue.id), admin).scalar_subquery()
    )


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

    def select_in_scope(self, admin: User, status: Optional[FlagStatus]) -> Select[Any]:
        """Flags on live issues in the admin's area, newest first."""
        statement = select(IssueFlag).where(_on_issues_in_scope(admin))
        if status is not None:
            statement = statement.where(IssueFlag.status == status)
        return statement.order_by(IssueFlag.created_at.desc(), IssueFlag.id.desc())

    async def find_in_scope_for_update(
        self, admin: User, flag_id: uuid.UUID
    ) -> Optional[IssueFlag]:
        return await self.session.scalar(
            select(IssueFlag)
            .where(IssueFlag.id == flag_id, _on_issues_in_scope(admin))
            .with_for_update(of=IssueFlag)
            .execution_options(populate_existing=True)
        )

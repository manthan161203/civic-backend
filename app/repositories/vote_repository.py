"""Issue upvotes and the counter they keep on the issue. Never commits.

Each vote is one row, unique per (issue, user); the counter moves in SQL and only when a row
was really inserted or deleted, so parallel votes neither double-count nor lose a
decrement.
"""

import uuid
from collections.abc import Collection
from datetime import datetime
from typing import Optional

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert

from app.models.issue_model import Issue
from app.models.issue_vote_model import IssueVote
from app.repositories.base_repository import BaseRepository


class VoteRepository(BaseRepository[IssueVote]):
    model = IssueVote

    async def insert_if_absent(
        self, issue_id: uuid.UUID, user_id: uuid.UUID
    ) -> Optional[uuid.UUID]:
        """The new vote's id, or None when the user had already voted."""
        return await self.session.scalar(
            insert(IssueVote)
            .values(id=uuid.uuid4(), issue_id=issue_id, user_id=user_id)
            .on_conflict_do_nothing(constraint="uq_issue_vote")
            .returning(IssueVote.id)
        )

    async def delete_if_present(self, issue_id: uuid.UUID, user_id: uuid.UUID) -> bool:
        """Whether a vote was removed."""
        removed_id = await self.session.scalar(
            delete(IssueVote)
            .where(IssueVote.issue_id == issue_id, IssueVote.user_id == user_id)
            .returning(IssueVote.id)
        )
        return removed_id is not None

    async def change_upvote_count(self, issue_id: uuid.UUID, change: int) -> int:
        """Add ``change`` to the issue's counter in SQL, never below zero; the new count."""
        new_count = await self.session.scalar(
            update(Issue)
            .where(Issue.id == issue_id)
            .values(upvote_count=func.greatest(Issue.upvote_count + change, 0))
            .returning(Issue.upvote_count)
        )
        return int(new_count or 0)

    async def find_upvote_count(self, issue_id: uuid.UUID) -> int:
        count = await self.session.scalar(select(Issue.upvote_count).where(Issue.id == issue_id))
        return int(count or 0)

    async def escalate_on_upvotes(
        self,
        issue_id: uuid.UUID,
        *,
        threshold: int,
        finished_statuses: Collection[str],
        escalated_at: datetime,
    ) -> bool:
        """Mark the issue escalated if it just reached ``threshold`` and is still open.

        One conditional UPDATE, so of several votes crossing the line together only one
        sees it succeed and sends the alerts.
        """
        escalated_id = await self.session.scalar(
            update(Issue)
            .where(
                Issue.id == issue_id,
                Issue.is_escalated.is_(False),
                Issue.is_deleted.is_(False),
                Issue.upvote_count >= threshold,
                Issue.status.not_in(list(finished_statuses)),
            )
            .values(is_escalated=True, escalated_at=escalated_at)
            .returning(Issue.id)
        )
        return escalated_id is not None

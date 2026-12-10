"""Issue bookmarks. Never commits."""

import uuid
from collections.abc import Iterable
from typing import Any, Optional

from sqlalchemy import ScalarResult, delete, select
from sqlalchemy.dialects.postgresql import insert

from app.models.issue_bookmark_model import IssueBookmark
from app.repositories.base_repository import BaseRepository


class BookmarkRepository(BaseRepository[IssueBookmark]):
    model = IssueBookmark

    async def insert_if_absent(
        self, issue_id: uuid.UUID, user_id: uuid.UUID
    ) -> Optional[uuid.UUID]:
        """The new bookmark's id, or None when the user had already bookmarked the issue."""
        return await self.session.scalar(
            insert(IssueBookmark)
            .values(id=uuid.uuid4(), issue_id=issue_id, user_id=user_id)
            .on_conflict_do_nothing(constraint="uq_issue_bookmark")
            .returning(IssueBookmark.id)
        )

    async def find_for_user(
        self, issue_id: uuid.UUID, user_id: uuid.UUID
    ) -> Optional[IssueBookmark]:
        return await self.session.scalar(
            select(IssueBookmark).where(
                IssueBookmark.issue_id == issue_id, IssueBookmark.user_id == user_id
            )
        )

    async def delete_if_present(self, issue_id: uuid.UUID, user_id: uuid.UUID) -> bool:
        """Whether a bookmark was removed."""
        removed_id = await self.session.scalar(
            delete(IssueBookmark)
            .where(IssueBookmark.issue_id == issue_id, IssueBookmark.user_id == user_id)
            .returning(IssueBookmark.id)
        )
        return removed_id is not None

    async def find_bookmarked_ids(
        self, user_id: uuid.UUID, issue_ids: Iterable[uuid.UUID]
    ) -> set[uuid.UUID]:
        issue_ids = list(issue_ids)
        if not issue_ids:
            return set()
        rows: ScalarResult[Any] = await self.session.scalars(
            select(IssueBookmark.issue_id).where(
                IssueBookmark.user_id == user_id, IssueBookmark.issue_id.in_(issue_ids)
            )
        )
        return set(rows.all())

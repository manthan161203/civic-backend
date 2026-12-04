"""Bookmarks: anyone who may open an issue may bookmark it, once.

The insert ignores a bookmark that already exists, so two taps at once both succeed
(check-then-insert answered the second with a 500).
"""

import uuid
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ResourceNotFoundError
from app.models.issue_bookmark_model import IssueBookmark
from app.models.user_model import User
from app.repositories.bookmark_repository import BookmarkRepository
from app.services.issue_query_service import get_readable_issue


@dataclass(frozen=True)
class BookmarkChange:
    bookmark: IssueBookmark
    is_created: bool


async def add_bookmark(session: AsyncSession, issue_id: uuid.UUID, user: User) -> BookmarkChange:
    """Bookmark the issue; bookmarking it again changes nothing."""
    await get_readable_issue(session, issue_id, user)
    repository = BookmarkRepository(session)
    created_id = await repository.insert_if_absent(issue_id, user.id)
    await session.commit()
    bookmark = await repository.find_for_user(issue_id, user.id)
    if bookmark is None:
        # Removed by a parallel request between the insert and this read.
        raise ResourceNotFoundError("Bookmark", issue_id)
    return BookmarkChange(bookmark, created_id is not None)


async def remove_bookmark(session: AsyncSession, issue_id: uuid.UUID, user: User) -> bool:
    """Whether a bookmark was removed. Works on any issue, so one on an issue that has since
    been deleted can still be cleared."""
    is_removed = await BookmarkRepository(session).delete_if_present(issue_id, user.id)
    await session.commit()
    return is_removed

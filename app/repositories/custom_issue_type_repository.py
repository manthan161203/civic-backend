"""Issue types typed under "other". Never commits."""

import uuid
from collections.abc import Sequence
from typing import Optional

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.models.custom_issue_type_model import CustomIssueType
from app.repositories.base_repository import BaseRepository


class CustomIssueTypeRepository(BaseRepository[CustomIssueType]):
    model = CustomIssueType

    async def count_use(self, slug: str, label: str, suggested_by: uuid.UUID) -> None:
        """Add one use of ``slug``, creating it on first use, in one statement.

        Updating and then inserting let two first uses of a new label both insert; the
        second hit the unique slug and the whole report failed with a 500.
        """
        statement = insert(CustomIssueType).values(
            id=uuid.uuid4(), label=label, slug=slug, suggested_by=suggested_by
        )
        await self.session.execute(
            statement.on_conflict_do_update(
                index_elements=["slug"],
                set_={"usage_count": CustomIssueType.usage_count + 1},
            )
        )

    async def find_by_slug(self, slug: str) -> Optional[CustomIssueType]:
        return await self.session.scalar(
            select(CustomIssueType).where(CustomIssueType.slug == slug)
        )

    async def list_all(self, *, is_approved: Optional[bool] = None) -> Sequence[CustomIssueType]:
        """Most used first."""
        statement = select(CustomIssueType)
        if is_approved is not None:
            statement = statement.where(CustomIssueType.is_approved.is_(is_approved))
        rows = await self.session.scalars(
            statement.order_by(CustomIssueType.usage_count.desc(), CustomIssueType.label)
        )
        return rows.all()

"""Shared reads for every repository.

Repositories hold the ``select()`` queries for one model and never commit; the
service that calls them owns the transaction (CLAUDE.md, target architecture).
"""

import uuid
from collections.abc import Sequence
from typing import Any, Generic, Optional, TypeVar

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

ModelT = TypeVar("ModelT")


class BaseRepository(Generic[ModelT]):
    model: type[ModelT]

    def __init__(self, session: AsyncSession):
        self.session = session

    async def find_by_id(self, record_id: uuid.UUID) -> Optional[ModelT]:
        """One row by primary key, or None."""
        return await self.session.get(self.model, record_id)

    async def list_page(
        self, statement: Select[Any], *, offset: int, limit: int
    ) -> tuple[Sequence[ModelT], int]:
        """One page of ``statement`` plus the total row count it would return."""
        total = await self.session.scalar(
            select(func.count()).select_from(statement.order_by(None).subquery())
        )
        rows = await self.session.scalars(statement.offset(offset).limit(limit))
        return rows.all(), int(total or 0)

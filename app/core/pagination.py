"""Page and size query parameters, and the page object lists return.

One definition so every ``/api/v1`` list pages the same way: 1-based ``page``,
``size`` between 1 and ``MAX_PAGE_SIZE``.
"""

from dataclasses import dataclass
from typing import Sequence, TypeVar

from fastapi import Query

from app.schemas.api_response_schemas import PageResponse

ItemT = TypeVar("ItemT")

DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100


@dataclass(frozen=True)
class PageParams:
    page: int
    size: int

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.size


def get_page_params(
    page: int = Query(1, ge=1, description="1-based page number"),
    size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE, description="Items per page"),
) -> PageParams:
    """FastAPI dependency: ``params: PageParams = Depends(get_page_params)``."""
    return PageParams(page=page, size=size)


def build_page(items: Sequence[ItemT], total: int, params: PageParams) -> PageResponse[ItemT]:
    return PageResponse[ItemT](items=list(items), total=total, page=params.page, size=params.size)

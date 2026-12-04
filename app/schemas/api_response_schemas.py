"""The one response envelope every ``/api/v1`` endpoint returns.

    {"success": true,  "data": ..., "message": "", "errors": null, "request_id": "..."}
    {"success": false, "data": null, "message": "...", "errors": [...], "request_id": "..."}

Lists put ``{"items", "total", "page", "size"}`` in ``data``. Errors are rendered
by the handlers in ``app/main.py``, so a route only ever returns the success
case. The unversioned legacy routes keep their old shapes until roadmap P6.
"""

from typing import Any, Generic, Optional, TypeVar

from pydantic import BaseModel, Field

from app.core.request_context import request_id_var

DataT = TypeVar("DataT")
ItemT = TypeVar("ItemT")


class ErrorDetail(BaseModel):
    """One problem with the request: which field (if any) and what is wrong."""

    field: Optional[str] = None
    message: str
    code: Optional[str] = None


class ApiResponse(BaseModel, Generic[DataT]):
    success: bool = True
    data: Optional[DataT] = None
    message: str = ""
    errors: Optional[list[ErrorDetail]] = None
    request_id: str = Field(default_factory=lambda: request_id_var.get())


class PageResponse(BaseModel, Generic[ItemT]):
    items: list[ItemT]
    total: int
    page: int
    size: int


def build_success(data: Any = None, message: str = "") -> dict:
    """The success envelope as a plain dict, for routes that build it by hand."""
    return ApiResponse[Any](data=data, message=message).model_dump(mode="json")


def build_error(message: str, errors: Optional[list[ErrorDetail]] = None) -> dict:
    """The failure envelope as a plain dict, for the exception handlers."""
    return ApiResponse[Any](success=False, message=message, errors=errors).model_dump(mode="json")

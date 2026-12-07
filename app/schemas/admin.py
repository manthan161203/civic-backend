"""
Admin Schemas
=============
Request/response models for admin dashboard and management endpoints.

Frontend Integration Notes:
- All admin endpoints require ``role="admin"`` — other roles get ``403 Forbidden``.
- Worker accounts are created by admins (workers cannot self-register).
- Dashboard stats refresh on every call (no caching).
"""

from uuid import UUID

from pydantic import BaseModel, Field


class AssignWorker(BaseModel):
    """Request body for ``POST /admin/issues/{id}/assign`` and ``POST /admin/issues/{id}/reassign``.

    Attributes:
        worker_id: UUID of the worker to assign to the issue. Must be an active worker.
    """

    worker_id: UUID = Field(..., description="UUID of the worker to assign")

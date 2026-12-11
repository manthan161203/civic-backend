"""Grants that let a sub-admin act in a place outside their own area, and their audit trail."""

import uuid
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

ScopeLevel = Literal["ward", "taluka", "district"]
# A grant lasts at most 30 days; with no duration it lasts until revoked.
MAX_OVERRIDE_MINUTES = 30 * 24 * 60


class OverrideGrantRequest(BaseModel):
    target_admin_id: uuid.UUID = Field(..., description="An active ward, taluka or district admin")
    scope_level: ScopeLevel
    target_scope_id: uuid.UUID = Field(..., description="The ward, taluka or district granted")
    reason: str = Field(..., min_length=3, max_length=500, description="An incident id or why")
    duration_minutes: Optional[int] = Field(
        None, gt=0, le=MAX_OVERRIDE_MINUTES, description="Omit for until revoked"
    )


class OverrideResponse(BaseModel):
    id: uuid.UUID
    granted_to_admin_id: uuid.UUID
    admin_name: str
    scope_level: ScopeLevel
    target_scope_id: uuid.UUID
    target_scope_name: Optional[str] = Field(
        None, description="The granted ward, taluka or district's name; null if it is gone"
    )
    reason: str
    override_until: Optional[datetime] = None
    revoked_at: Optional[datetime] = None
    created_at: datetime


class OverrideLogEntryResponse(BaseModel):
    id: uuid.UUID
    admin_id: uuid.UUID
    admin_name: str = Field(..., description='"Unknown" when the account is gone')
    admin_role: str
    target_scope: str = Field(..., description="<level>:<id>, as stored")
    target_scope_name: Optional[str] = Field(
        None, description="The ward, taluka or district's name; null if it is gone"
    )
    accessed_resource_type: str
    reason: str
    created_at: datetime
    expires_at: Optional[datetime] = None
    is_active: bool

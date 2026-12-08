"""
AdminOverrideLog — audit trail for cross-scope admin access
===========================================================
One row each time a grant is made or revoked: who, which place, why, and until when.
``app/services/admin_override_service.py`` writes it.
"""

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, String, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class AdminOverrideLog(Base):
    __tablename__ = "admin_override_logs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    admin_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id"), nullable=False, index=True
    )
    admin_role: Mapped[str] = mapped_column(String(50), nullable=False)
    # "ward:<id>", "taluka:<id>" or "district:<id>".
    target_scope: Mapped[str] = mapped_column(String(255), nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    # "override_grant" or "override_revoke".
    accessed_resource_type: Mapped[str] = mapped_column(String(50), nullable=False)
    accessed_resource_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    override_until: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )

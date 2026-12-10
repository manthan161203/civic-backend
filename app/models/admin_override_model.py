"""
AdminOverride Model — Emergency Cross-Scope Access
==================================================
A super admin grants a sub-admin access to another ward, taluka or district, for a time or
until revoked. The scope helpers in ``app/core/deps.py`` allow every live grant (not
revoked, not expired) alongside the admin's own area.
"""

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, func, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class AdminOverride(Base):
    __tablename__ = "admin_overrides"
    __table_args__ = (
        # The hot query is "which live grants does this admin hold?", so only unrevoked
        # rows are indexed.
        Index(
            "ix_admin_overrides_active",
            "granted_to_admin_id",
            "revoked_at",
            postgresql_where=text("revoked_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    granted_by_admin_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id"), nullable=False, index=True
    )
    granted_to_admin_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id"), nullable=False, index=True
    )
    # "ward", "taluka" or "district", and the id of that place.
    scope_level: Mapped[str] = mapped_column(String(50), nullable=False)
    target_scope_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    # None means until revoked.
    override_until: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    revoked_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    revoked_by: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    granted_by_admin = relationship(
        "User",
        foreign_keys=[granted_by_admin_id],
        primaryjoin="AdminOverride.granted_by_admin_id == User.id",
        viewonly=True,
    )
    granted_to_admin = relationship(
        "User",
        foreign_keys=[granted_to_admin_id],
        primaryjoin="AdminOverride.granted_to_admin_id == User.id",
        viewonly=True,
    )

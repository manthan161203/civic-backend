"""
IssueSquad Model — Multi-worker team assignments for large issues
=================================================================
Allows creating squads for complex issues (e.g., fallen tree, major pipe burst)
where a lead worker coordinates with assistant workers.

Design:
- ``lead_worker_id`` is the primary responsible worker
- ``assistant_ids`` is a JSON array of additional worker UUIDs
- Links back to the parent ``Issue`` via ``issue_id``
- ``status`` tracks squad lifecycle: active → completed → disbanded
"""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any, Optional

from sqlalchemy import DateTime, Enum, ForeignKey, Text, func
from sqlalchemy.dialects.postgresql import JSON, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base

if TYPE_CHECKING:
    from app.models.issue_model import Issue
    from app.models.user_model import User


class IssueSquad(Base):
    __tablename__ = "issue_squads"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    issue_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("issues.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    lead_worker_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    # JSON array of assistant worker UUIDs (strings)
    assistant_ids: Mapped[list[Any]] = mapped_column(JSON, default=list, nullable=False)
    status: Mapped[str] = mapped_column(
        Enum("active", "completed", "disbanded", name="squad_status"),
        nullable=False,
        default="active",
    )
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    issue: Mapped["Issue"] = relationship("Issue", backref="squad")
    lead_worker: Mapped[Optional["User"]] = relationship("User", foreign_keys=[lead_worker_id])

"""
Notification Model — In-app notifications for all users
========================================================
Every significant event (task assignment, status update, resolution, escalation)
creates a Notification record. FCM push is also sent but is best-effort;
the DB record is the source of truth for the in-app inbox.

Types:
  - status_update : issue status changed (in_progress, etc.)
  - assignment    : worker assigned a new task
  - resolution    : citizen's issue resolved
  - system        : escalation, blocked task, poor AI quality, announcements
"""

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, DateTime, Enum, Float, ForeignKey, Index, String, Text, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (
        # The inbox lists a user's newest first and counts their unread ones. A
        # migration created an index on user_id and a later one dropped it, so
        # both read every notification of every user.
        Index("ix_notifications_user_id_created_at", "user_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    issue_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("issues.id", ondelete="CASCADE"), nullable=True
    )
    title: Mapped[str] = mapped_column(String, nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    type: Mapped[str] = mapped_column(
        Enum("status_update", "assignment", "resolution", "system", name="notification_type"),
        nullable=False,
    )
    is_read: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # What the app opens on a tap, e.g. "open_issue", "rate_issue", "view_task".
    action_type: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    location_lat: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    location_lng: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    user = relationship("User", back_populates="notifications")
    issue = relationship("Issue", back_populates="notifications")

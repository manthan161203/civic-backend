"""
AdminMessage — inter-admin communication
========================================
A message between admins, for escalation, incidents and general coordination across the
hierarchy (``app/services/admin_message_service.py``). ``is_read`` is the time it was read,
NULL while unread.
"""

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, String, Text, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class AdminMessage(Base):
    __tablename__ = "admin_messages"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    sender_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id"), nullable=False, index=True
    )
    receiver_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id"), nullable=False, index=True
    )
    subject: Mapped[str] = mapped_column(String(255), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    # general | issue | worker | incident | escalation
    message_type: Mapped[Optional[str]] = mapped_column(String(50), default="general")
    # issue | worker | incident, and its id
    related_resource_type: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    related_resource_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    # When it was read; NULL while unread.
    is_read: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # normal | urgent | critical
    is_urgent: Mapped[Optional[str]] = mapped_column(String(50), default="normal")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    sender = relationship("User", foreign_keys=[sender_id], back_populates="messages_sent")
    receiver = relationship("User", foreign_keys=[receiver_id], back_populates="messages_received")

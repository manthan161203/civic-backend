"""
Announcement Model — Admin broadcast messages
=============================================
Admins can broadcast messages to citizens at various scopes:
  - ward   → only citizens in a specific ward
  - taluka → all citizens in a taluka
  - district → all citizens in a district
  - state  → everyone

Citizens receive push notifications when a matching announcement is created.
"""

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, Enum, Float, ForeignKey, String, Text, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class Announcement(Base):
    __tablename__ = "announcements"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    author_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Scope determines who sees this announcement.
    scope: Mapped[str] = mapped_column(
        Enum("ward", "taluka", "district", "state", name="announcement_scope"),
        nullable=False,
        default="ward",
    )
    # The target place, whichever matches the scope; the others are NULL.
    ward_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("wards.id", ondelete="SET NULL"), nullable=True, index=True
    )
    taluka_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("talukas.id", ondelete="SET NULL"), nullable=True, index=True
    )
    district_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("districts.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    location_lat: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    location_lng: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # Push fan-out is done by the `jobs` service, not by the request that
    # created the announcement. NULL means "not yet delivered".
    #
    # It used to run inline: one INSERT + one COMMIT + one blocking FCM call per
    # recipient, inside the POST handler. A state-scoped announcement to 200k
    # citizens was 200k sequential commits in a single HTTP request. The whole
    # loop was wrapped in `except Exception: logger.warning("non-fatal")`, so a
    # total delivery failure still returned 201 Created with no indication.
    push_dispatched_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )
    # Set on every UPDATE. Needed because an announcement can now be edited
    # after it has been delivered, and "created 3 days ago" alone would not tell
    # a reader that the text in front of them is not the text that went out.
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    author = relationship("User")

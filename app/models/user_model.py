"""
User Model — Core user account for all roles
=============================================
A single users table covers every actor in the system:
  - citizen   — reports issues, rates resolutions, subscribes to wards
  - worker    — receives and resolves assigned tasks
  - ward_admin / taluka_admin / district_admin — scoped admin hierarchy
  - admin     — super-admin with full access across all geographies

Auth methods supported per user:
  - Phone OTP (phone column)
  - Google OAuth (google_id column)
  - Aadhaar KYC (aadhar_hash — SHA-256, never stored plaintext)
"""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Optional

from sqlalchemy import Boolean, DateTime, Enum, Float, ForeignKey, Index, String, func, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base

if TYPE_CHECKING:
    from app.models.admin_message_model import AdminMessage
    from app.models.issue_model import Issue
    from app.models.notification_model import Notification


class User(Base):
    __tablename__ = "users"
    # Routing and alerts look up active users by role; the SOS warning finds active citizens
    # by their saved home (migration g5b6c7d8e9).
    __table_args__ = (
        Index("ix_users_active_role", "role", postgresql_where=text("is_active")),
        Index(
            "ix_users_active_citizen_home",
            "latitude",
            "longitude",
            postgresql_where=text("role = 'citizen' AND is_active"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)

    # Phone is nullable: Google/Aadhar users may not have a phone linked yet
    phone: Mapped[Optional[str]] = mapped_column(String, unique=True, nullable=True, index=True)
    email: Mapped[Optional[str]] = mapped_column(String, unique=True, nullable=True, index=True)
    # When Civic confirmed this user controls ``email``: a sign-in or reset code sent only to
    # that address, a Google account that vouches for it, or an admin's invitation. Cleared
    # when the user changes the address themselves. Google sign-in links to an existing
    # account by email only when this is set.
    email_verified_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    name: Mapped[Optional[str]] = mapped_column(String, nullable=True)

    # Role hierarchy (ascending privilege):
    #   citizen < worker < ward_admin < taluka_admin < district_admin < admin (super)
    role: Mapped[str] = mapped_column(
        Enum(
            "citizen",
            "worker",
            "ward_admin",
            "taluka_admin",
            "district_admin",
            "admin",  # super-admin (state-level)
            name="user_role",
        ),
        nullable=False,
        default="citizen",
    )

    # Legacy string ward (kept for backward compat + display)
    ward: Mapped[Optional[str]] = mapped_column(String, nullable=True)

    # Structured location FK (used for hierarchy scoping)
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

    # Department (workers and routing)
    # water, roads, electricity, sanitation, parks, other
    department: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)

    language: Mapped[str] = mapped_column(
        Enum("en", "hi", "gu", name="user_language"), nullable=False, default="en"
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_online: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )  # app open / connected
    is_available: Mapped[bool] = mapped_column(
        Boolean, default=True, nullable=False
    )  # accepting new assignments

    # The device this account last signed in on. Indexed: signing in on a phone another
    # account used clears the token from that account, so it stops getting their pushes.
    fcm_token: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)

    # Profile photo URL (stored by upload service)
    profile_photo_url: Mapped[Optional[str]] = mapped_column(String, nullable=True)

    # Social / national-ID auth
    google_id: Mapped[Optional[str]] = mapped_column(String, unique=True, nullable=True, index=True)
    aadhar_hash: Mapped[Optional[str]] = mapped_column(
        String(64), unique=True, nullable=True, index=True
    )  # SHA-256 of Aadhar number
    aadhar_verified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    # Password-based auth (nullable for OTP/OAuth-only users)
    password_hash: Mapped[Optional[str]] = mapped_column(String, nullable=True)

    # Access tokens issued before this instant are rejected by get_current_user.
    #
    # Refresh tokens are revocable through the refresh_tokens table, but access
    # tokens are stateless — nothing consulted that table on the request path, so
    # "change my password because I've been compromised" left every stolen access
    # token working until it expired. Bumping this to now() invalidates them all
    # without needing a denylist store. Set on password change, password reset,
    # and administrative deactivation.
    tokens_valid_from: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # Worker invitation tracking (pending workers who haven't changed password yet)
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    invitation_sent_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )

    # Worker live location (updated by worker app)
    latitude: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    longitude: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    location_updated_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    reported_issues: Mapped[list["Issue"]] = relationship(
        "Issue", foreign_keys="Issue.reporter_id", back_populates="reporter"
    )
    assigned_issues: Mapped[list["Issue"]] = relationship(
        "Issue", foreign_keys="Issue.assigned_worker_id", back_populates="assigned_worker"
    )
    notifications: Mapped[list["Notification"]] = relationship(
        "Notification", back_populates="user"
    )
    messages_sent: Mapped[list["AdminMessage"]] = relationship(
        "AdminMessage", foreign_keys="AdminMessage.sender_id", back_populates="sender"
    )
    messages_received: Mapped[list["AdminMessage"]] = relationship(
        "AdminMessage", foreign_keys="AdminMessage.receiver_id", back_populates="receiver"
    )

    @property
    def has_password(self) -> bool:
        """Whether the account has a password; the apps offer "set a password" when it has none.
        Read by ``UserResponse``, so the hash itself never leaves the server."""
        return bool(self.password_hash)

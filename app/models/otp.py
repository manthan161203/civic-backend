"""
OTP Model — Short-lived one-time codes for sign-in, password reset and phone change
===================================================================================
Codes are issued and checked only through ``app/services/otp_service.py``:

  - ``code_hash``     — HMAC of the code, keyed with SECRET_KEY; never the code itself.
  - ``purpose``       — login | password_reset | phone_change | aadhaar; a code works only
                        for the purpose it was sent for.
  - ``attempt_count`` — wrong guesses; the code is burned at the service's limit.
  - ``is_used``       — consumed, superseded by a newer code, or burned.
  - ``expires_at``    — 10 minutes after creation.

Expired codes are purged hourly by the jobs process.
"""

import uuid

from sqlalchemy import Boolean, CheckConstraint, Column, DateTime, Index, Integer, String, func
from sqlalchemy.dialects.postgresql import UUID

from app.database import Base


class OTP(Base):
    __tablename__ = "otps"
    __table_args__ = (
        CheckConstraint(
            "purpose IN ('login', 'password_reset', 'phone_change', 'aadhaar')",
            name="ck_otps_purpose",
        ),
        Index("ix_otps_phone_purpose", "phone", "purpose"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    phone = Column(String, nullable=False, index=True)
    purpose = Column(String(20), nullable=False)
    code_hash = Column(String(64), nullable=False)
    attempt_count = Column(Integer, nullable=False, default=0, server_default="0")
    expires_at = Column(DateTime(timezone=True), nullable=False)
    is_used = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

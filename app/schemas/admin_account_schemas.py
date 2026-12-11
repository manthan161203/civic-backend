"""Admin accounts below the caller, role changes, and deleting a user."""

import uuid
from typing import Literal, Optional

from pydantic import BaseModel, Field

from app.constants.enums import Language, UserRole

PHONE_PATTERN = r"^\+91\d{10}$"
EMAIL_PATTERN = r"^[^\s@]+@[^\s@]+\.[^\s@]+$"
EMAIL_MAX_LENGTH = 254
EMAIL_DESCRIPTION = (
    "Where sign-in codes go while OTP_DELIVERY is email (then required on create); unique. "
    "The admin entering it vouches for it, so it counts as verified."
)

SubAdminRole = Literal[UserRole.WARD_ADMIN, UserRole.TALUKA_ADMIN, UserRole.DISTRICT_ADMIN]


class SubAdminCreateRequest(BaseModel):
    """The place that matches the role is required: a ward for a ward admin, a taluka for a
    taluka admin, a district for a district admin. The places above it are filled in."""

    phone: str = Field(..., pattern=PHONE_PATTERN)
    name: str = Field(..., min_length=2)
    email: Optional[str] = Field(
        None, pattern=EMAIL_PATTERN, max_length=EMAIL_MAX_LENGTH, description=EMAIL_DESCRIPTION
    )
    role: SubAdminRole
    ward_id: Optional[uuid.UUID] = None
    taluka_id: Optional[uuid.UUID] = None
    district_id: Optional[uuid.UUID] = None
    language: Language = Language.ENGLISH


class SubAdminUpdateRequest(BaseModel):
    """Only the fields sent change. A new place must lie inside the caller's area."""

    name: Optional[str] = None
    phone: Optional[str] = Field(None, pattern=PHONE_PATTERN)
    email: Optional[str] = Field(
        None, pattern=EMAIL_PATTERN, max_length=EMAIL_MAX_LENGTH, description=EMAIL_DESCRIPTION
    )
    role: Optional[SubAdminRole] = None
    ward_id: Optional[uuid.UUID] = None
    taluka_id: Optional[uuid.UUID] = None
    district_id: Optional[uuid.UUID] = None


class UserRoleChangeRequest(BaseModel):
    role: UserRole

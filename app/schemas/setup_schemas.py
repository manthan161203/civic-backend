"""First-run setup: creating the first super admin."""

from typing import Optional

from pydantic import BaseModel, Field

from app.constants.enums import Language

SETUP_PHONE_PATTERN = r"^\+?[1-9]\d{9,14}$"


class AdminSetupRequest(BaseModel):
    """The first super admin. A number without a country code is taken as Indian (+91)."""

    phone: str = Field(
        ..., pattern=SETUP_PHONE_PATTERN, examples=["+919876543210"], description="10-15 digits"
    )
    name: str = Field(..., min_length=2, max_length=100)
    ward: Optional[str] = Field(default=None, max_length=200)
    language: Language = Language.ENGLISH


class SetupStatusResponse(BaseModel):
    setup_required: bool = Field(description="No admin exists yet: show the setup screen")

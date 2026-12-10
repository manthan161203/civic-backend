"""The public website's contact form."""

import re
from typing import Optional

from pydantic import BaseModel, Field, field_validator

from app.constants.contact import (
    CONTACT_EMAIL_MAX_LENGTH,
    CONTACT_HONEYPOT_MAX_LENGTH,
    CONTACT_MESSAGE_MAX_LENGTH,
    CONTACT_MESSAGE_MIN_LENGTH,
    CONTACT_NAME_MAX_LENGTH,
    CONTACT_PHONE_MAX_LENGTH,
    ContactTopic,
)

EMAIL_PATTERN = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
PHONE_PATTERN = re.compile(r"^\+?[0-9][0-9 \-]{6,18}[0-9]$")
# Every control character except tab and newline, which a written message may contain.
MESSAGE_CONTROL_CHARACTERS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
# A single-line field must not carry line breaks either: they are how a header would be forged.
LINE_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")


class ContactMessageRequest(BaseModel):
    """A message to the support team from the website, without an account."""

    name: str = Field(..., min_length=2, max_length=CONTACT_NAME_MAX_LENGTH)
    email: str = Field(..., max_length=CONTACT_EMAIL_MAX_LENGTH, description="Where we reply")
    phone: Optional[str] = Field(None, max_length=CONTACT_PHONE_MAX_LENGTH)
    topic: ContactTopic = ContactTopic.GENERAL
    message: str = Field(
        ..., min_length=CONTACT_MESSAGE_MIN_LENGTH, max_length=CONTACT_MESSAGE_MAX_LENGTH
    )
    website: str = Field(
        "",
        max_length=CONTACT_HONEYPOT_MAX_LENGTH,
        description="Leave empty. The form hides this field from people; bots fill it in.",
    )

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        # Refused before whitespace is tidied, which would otherwise turn a line break into a space.
        if LINE_CONTROL_CHARACTERS.search(value):
            raise ValueError("Enter your name on one line")
        value = " ".join(value.split())
        if len(value) < 2:
            raise ValueError("Enter your name")
        return value

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        value = value.strip()
        if LINE_CONTROL_CHARACTERS.search(value) or not EMAIL_PATTERN.match(value):
            raise ValueError("Enter a valid email address")
        return value

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, value: Optional[str]) -> Optional[str]:
        if value is None or not value.strip():
            return None
        value = value.strip()
        if not PHONE_PATTERN.match(value):
            raise ValueError("Enter a valid phone number, or leave it empty")
        return value

    @field_validator("message")
    @classmethod
    def validate_message(cls, value: str) -> str:
        value = MESSAGE_CONTROL_CHARACTERS.sub("", value).strip()
        if len(value) < CONTACT_MESSAGE_MIN_LENGTH:
            raise ValueError(f"Write at least {CONTACT_MESSAGE_MIN_LENGTH} characters")
        return value

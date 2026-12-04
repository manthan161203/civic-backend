"""Take personal numbers out of text before it is sent to an AI model.

Phone numbers, Aadhaar numbers and email addresses that a citizen typed into a
description or a chat message are replaced with a marker. The model never needs them,
and they must not leave our systems.
"""

import re

PHONE_MARKER = "[phone]"
AADHAAR_MARKER = "[aadhaar]"
EMAIL_MARKER = "[email]"

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# Twelve digits, optionally in groups of four: an Aadhaar number. Checked before phones, so
# its digits are not taken for a phone number.
_AADHAAR = re.compile(r"(?<!\d)\d{4}[ -]?\d{4}[ -]?\d{4}(?!\d)")
# An Indian mobile number, with or without +91 / 0, and with spaces or dashes inside.
_PHONE = re.compile(r"(?<!\d)(?:\+?91[ -]?|0)?[6-9]\d{4}[ -]?\d{5}(?!\d)")


def redact_personal_numbers(text: str) -> str:
    """``text`` with emails, Aadhaar numbers and phone numbers replaced by markers."""
    text = _EMAIL.sub(EMAIL_MARKER, text)
    text = _AADHAAR.sub(AADHAAR_MARKER, text)
    return _PHONE.sub(PHONE_MARKER, text)

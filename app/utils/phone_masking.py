"""Phone numbers in logs: show only enough to tell two apart."""

# Digits kept at the end of a masked number.
VISIBLE_DIGITS = 4


def mask_phone(phone: str | None) -> str:
    """``+919812345678`` becomes ``+91******5678``; anything short is masked entirely."""
    if not phone:
        return "<no phone>"
    if len(phone) <= VISIBLE_DIGITS + 3:
        return "*" * len(phone)
    return phone[:3] + "*" * (len(phone) - 3 - VISIBLE_DIGITS) + phone[-VISIBLE_DIGITS:]

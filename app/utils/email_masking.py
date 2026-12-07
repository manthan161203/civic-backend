"""Email addresses shown back to a user who has not signed in yet: enough to recognise their own."""

# Characters of the local part kept at the start of a masked address.
VISIBLE_LOCAL_CHARACTERS = 1
MASK = "•••"


def mask_email(email: str | None) -> str:
    """``ravi.kumar@gmail.com`` becomes ``r•••@gmail.com``; the domain stays readable."""
    if not email or "@" not in email:
        return MASK
    local, _, domain = email.partition("@")
    return f"{local[:VISIBLE_LOCAL_CHARACTERS]}{MASK}@{domain}"

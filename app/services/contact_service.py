"""The public website's contact form: a message from a visitor, emailed to the support team."""

from app.core.config import settings
from app.core.exceptions import ServiceUnavailableError
from app.core.logger import get_logger
from app.schemas.contact_schemas import ContactMessageRequest
from app.services import email_service

logger = get_logger(__name__)


async def send_contact_message(contact: ContactMessageRequest) -> None:
    """Email the message to SUPPORT_EMAIL.

    A filled-in honeypot field means a bot: the message is dropped, and the caller still
    answers as if it was sent, so the bot learns nothing to adapt to.

    Raises:
        ServiceUnavailableError: when the email could not be sent.
    """
    if contact.website.strip():
        logger.info("Contact form honeypot was filled in; the message was dropped")
        return

    if not await email_service.send_contact_message(contact):
        raise ServiceUnavailableError(
            "Your message could not be sent just now. Please try again in a few minutes, "
            f"or email us at {settings.SUPPORT_EMAIL}."
        )

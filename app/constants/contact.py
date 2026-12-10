"""The public website's contact form (``POST /api/v1/public/contact``)."""

from enum import StrEnum

# Per client address. The form needs no account, so this is what keeps it from becoming a way to
# flood the support mailbox.
CONTACT_RATE_LIMIT = "5/hour"

CONTACT_NAME_MAX_LENGTH = 100
CONTACT_EMAIL_MAX_LENGTH = 254
CONTACT_PHONE_MAX_LENGTH = 20
CONTACT_MESSAGE_MIN_LENGTH = 10
CONTACT_MESSAGE_MAX_LENGTH = 2000
CONTACT_HONEYPOT_MAX_LENGTH = 200


class ContactTopic(StrEnum):
    """What a website visitor writes to the support team about."""

    GENERAL = "general"
    REPORTING_HELP = "reporting_help"
    ACCOUNT = "account"
    PARTNERSHIP = "partnership"
    OTHER = "other"


CONTACT_TOPIC_LABELS: dict[ContactTopic, str] = {
    ContactTopic.GENERAL: "General question",
    ContactTopic.REPORTING_HELP: "Help reporting an issue",
    ContactTopic.ACCOUNT: "Account or sign-in",
    ContactTopic.PARTNERSHIP: "Municipality or partnership",
    ContactTopic.OTHER: "Something else",
}

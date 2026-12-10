"""Kinds, states and limits of messages in the outbox (``app/services/outbox_service.py``)."""

from datetime import timedelta
from enum import StrEnum


class OutboxKind(StrEnum):
    PUSH = "push"
    SMS = "sms"


class OutboxStatus(StrEnum):
    PENDING = "pending"
    # Claimed by a drainer. A message stuck here longer than OUTBOX_CLAIM_TIMEOUT belonged to a
    # drainer that crashed, and is claimed again.
    SENDING = "sending"
    SENT = "sent"
    # Every attempt failed; kept for inspection, never retried.
    DEAD = "dead"


OUTBOX_MAX_ATTEMPTS = 8
OUTBOX_BATCH_SIZE = 50
OUTBOX_CLAIM_TIMEOUT = timedelta(minutes=5)
# The wait before retry n is OUTBOX_RETRY_BASE * 2**(n - 1), at most OUTBOX_RETRY_MAX.
OUTBOX_RETRY_BASE = timedelta(seconds=30)
OUTBOX_RETRY_MAX = timedelta(hours=1)
# Delivered and dead messages are deleted by the cleanup job after this long.
OUTBOX_RETENTION = timedelta(days=7)

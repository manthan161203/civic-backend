"""Limits for Idempotency-Key handling (``app/core/idempotency.py``)."""

import re
from datetime import timedelta

# The clients send a UUID; anything else of reasonable size and characters is accepted too.
IDEMPOTENCY_KEY_PATTERN = re.compile(r"^[A-Za-z0-9_\-:.]{8,100}$")
# A key whose first request has not finished after this long belonged to a request that died.
IDEMPOTENCY_ABANDONED_AFTER = timedelta(seconds=60)
# Keys are forgotten after this long (the cleanup job deletes them).
IDEMPOTENCY_KEY_RETENTION = timedelta(hours=24)
# A response larger than this is not stored; its key is released instead.
IDEMPOTENCY_MAX_STORED_RESPONSE_BYTES = 256 * 1024

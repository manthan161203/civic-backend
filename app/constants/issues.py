"""Groups of issue statuses that several queries share."""

from app.constants.enums import IssueStatus

# Somebody still has to act on these.
OPEN_ISSUE_STATUSES = (IssueStatus.OPEN, IssueStatus.ASSIGNED, IssueStatus.IN_PROGRESS)

# Work on these is finished.
FINISHED_ISSUE_STATUSES = (IssueStatus.RESOLVED, IssueStatus.CLOSED)

# First key of the two-key advisory lock that makes a citizen's reports count against the daily
# limit one at a time (the second key hashes the reporter id). The OTP lock uses 7301
# (app/constants/auth.py); give every new lock family its own number.
DAILY_REPORT_LOCK_NAMESPACE = 7302

# Shown for an assigned worker who has no name on record. Never fall back to the phone number:
# every citizen who can read the issue would see it.
UNNAMED_WORKER_LABEL = "Assigned worker"

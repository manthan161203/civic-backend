"""Groups of issue statuses that several queries share."""

from app.constants.enums import IssuePriority, IssueSeverity, IssueStatus

# Somebody still has to act on these.
OPEN_ISSUE_STATUSES = (IssueStatus.OPEN, IssueStatus.ASSIGNED, IssueStatus.IN_PROGRESS)

# Work on these is finished.
FINISHED_ISSUE_STATUSES = (IssueStatus.RESOLVED, IssueStatus.CLOSED)

# The nearby map returns at most this many issues, closest first. The database returns at most
# NEARBY_MAX_CANDIDATES from the bounding box (ordered by rough distance) for the exact check.
NEARBY_MAX_RESULTS = 200
NEARBY_MAX_CANDIDATES = 1000

# Each list on the SLA dashboard shows at most this many issues; its count stays exact.
SLA_DASHBOARD_MAX_LISTED = 100

# First key of the two-key advisory lock that makes a citizen's reports count against the daily
# limit one at a time (the second key hashes the reporter id). The OTP lock uses 7301
# (app/constants/auth.py); give every new lock family its own number.
DAILY_REPORT_LOCK_NAMESPACE = 7302

# Shown for an assigned worker who has no name on record. Never fall back to the phone number:
# every citizen who can read the issue would see it.
UNNAMED_WORKER_LABEL = "Assigned worker"

# An AI photo classification below this confidence goes to the admins' review lists.
AI_LOW_CONFIDENCE = 0.7

# The resolution quality the AI check gives a fix that does not look done.
AI_POOR_RESOLUTION_QUALITY = "poor"

# A new report without these gets them.
ISSUE_SEVERITY_DEFAULT = IssueSeverity.MEDIUM.value
ISSUE_PRIORITY_DEFAULT = IssuePriority.MEDIUM.value

# A citizen may report at most this many issues per calendar day (APP_TIMEZONE).
DAILY_ISSUE_LIMIT_CITIZEN = 10

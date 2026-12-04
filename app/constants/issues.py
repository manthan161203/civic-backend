"""Groups of issue statuses that several queries share."""

from app.constants.enums import IssueStatus

# Somebody still has to act on these.
OPEN_ISSUE_STATUSES = (IssueStatus.OPEN, IssueStatus.ASSIGNED, IssueStatus.IN_PROGRESS)

# Work on these is finished.
FINISHED_ISSUE_STATUSES = (IssueStatus.RESOLVED, IssueStatus.CLOSED)

# Shown for an assigned worker who has no name on record. Never fall back to the phone number:
# every citizen who can read the issue would see it.
UNNAMED_WORKER_LABEL = "Assigned worker"

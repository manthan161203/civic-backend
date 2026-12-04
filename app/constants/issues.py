"""Groups of issue statuses that several queries share."""

from app.constants.enums import IssueStatus

# Somebody still has to act on these.
OPEN_ISSUE_STATUSES = (IssueStatus.OPEN, IssueStatus.ASSIGNED, IssueStatus.IN_PROGRESS)

# Work on these is finished.
FINISHED_ISSUE_STATUSES = (IssueStatus.RESOLVED, IssueStatus.CLOSED)

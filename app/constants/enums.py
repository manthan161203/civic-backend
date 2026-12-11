"""The closed sets of values the database enforces, as StrEnums.

Each member's value is exactly the label stored in the matching Postgres enum,
so these back the existing columns with no data migration. Code compares against
these members instead of raw strings (CLAUDE.md, conventions). The older
lowercase-member enums in ``app/schemas/issue_schemas.py`` move here domain by domain in
roadmap P4.
"""

from enum import StrEnum


class UserRole(StrEnum):
    """Postgres ``user_role``, lowest to highest privilege."""

    CITIZEN = "citizen"
    WORKER = "worker"
    WARD_ADMIN = "ward_admin"
    TALUKA_ADMIN = "taluka_admin"
    DISTRICT_ADMIN = "district_admin"
    ADMIN = "admin"


ADMIN_ROLES = frozenset(
    {UserRole.WARD_ADMIN, UserRole.TALUKA_ADMIN, UserRole.DISTRICT_ADMIN, UserRole.ADMIN}
)


class IssueStatus(StrEnum):
    """Postgres ``issue_status``. Escalated and blocked are flags, not statuses."""

    OPEN = "open"
    ASSIGNED = "assigned"
    IN_PROGRESS = "in_progress"
    RESOLVED = "resolved"
    CLOSED = "closed"


class FlagReason(StrEnum):
    """Postgres ``flag_reason``: why a reader reported an issue or a comment."""

    SPAM = "spam"
    INAPPROPRIATE = "inappropriate"
    DUPLICATE = "duplicate"
    FALSE_REPORT = "false_report"
    OTHER = "other"


class FlagStatus(StrEnum):
    """Postgres ``flag_status``."""

    PENDING = "pending"
    REVIEWED = "reviewed"
    DISMISSED = "dismissed"


class DisputeStatus(StrEnum):
    """Postgres ``dispute_status``: open → under_review → accepted or rejected."""

    OPEN = "open"
    UNDER_REVIEW = "under_review"
    ACCEPTED = "accepted"
    REJECTED = "rejected"


ACTIVE_DISPUTE_STATUSES = (DisputeStatus.OPEN, DisputeStatus.UNDER_REVIEW)
DECIDED_DISPUTE_STATUSES = (DisputeStatus.ACCEPTED, DisputeStatus.REJECTED)


class IssuePriority(StrEnum):
    """Postgres ``issue_priority``."""

    URGENT = "urgent"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class IssueSeverity(StrEnum):
    """Postgres ``issue_severity``."""

    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class Language(StrEnum):
    """Postgres ``user_language``."""

    ENGLISH = "en"
    HINDI = "hi"
    GUJARATI = "gu"


class LocationLevel(StrEnum):
    """One level of the district → taluka → ward hierarchy."""

    DISTRICT = "district"
    TALUKA = "taluka"
    WARD = "ward"


class AnnouncementScope(StrEnum):
    """Postgres ``announcement_scope``: who an announcement is for."""

    WARD = "ward"
    TALUKA = "taluka"
    DISTRICT = "district"
    STATE = "state"


class ComplaintReason(StrEnum):
    """Postgres ``complaint_reason``: why a citizen complains about a worker."""

    RUDE_BEHAVIOR = "rude_behavior"
    POOR_WORK = "poor_work"
    DELAYED = "delayed"
    NO_SHOW = "no_show"
    OTHER = "other"


class ComplaintStatus(StrEnum):
    """Postgres ``complaint_status``: pending → investigating → resolved or dismissed."""

    PENDING = "pending"
    INVESTIGATING = "investigating"
    RESOLVED = "resolved"
    DISMISSED = "dismissed"


ACTIVE_COMPLAINT_STATUSES = (ComplaintStatus.PENDING, ComplaintStatus.INVESTIGATING)

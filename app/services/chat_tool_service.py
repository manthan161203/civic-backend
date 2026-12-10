"""The only data the chat assistant can reach: typed lookups scoped to the signed-in user.

The assistant was once handed a tool that ran model-written SQL on the application's
read-write connection, guarded by a paragraph of prompt text. A prompt is data and the
user controls data, so "ignore previous instructions" was a one-line bypass to
``SELECT code, phone FROM otps``.

These lookups cannot be misused that way, because none of them takes SQL. Each one takes
typed arguments, runs a fixed ORM query, and applies the scope of the authenticated
``User`` it was built for, never a scope the model supplies. The worst a prompt injection
can do is call a legitimate lookup with unhelpful arguments. Scope comes from the same
helpers the REST routes use (:func:`app.services.issue_access_service.scoped_issue_query`
and :func:`app.core.deps.user_scope_filter`), so the assistant never sees more than the
same user's screens would show.

The lookups use the request's sync session; :mod:`app.services.chat_service` runs each one
through ``AsyncSession.run_sync``.
"""

import re
from dataclasses import dataclass
from typing import Any, Callable, Optional

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import String, cast, func, or_
from sqlalchemy.orm import Session

from app.constants.enums import ADMIN_ROLES, IssueStatus, UserRole
from app.core.deps import user_scope_filter
from app.core.time import local_tz, now_utc
from app.models.announcement_model import Announcement
from app.models.issue_model import Issue
from app.models.reward_model import RewardTransaction, UserBadge
from app.models.user_model import User
from app.models.worker_shift_model import WorkerShift
from app.services.issue_access_service import scoped_issue_query
from app.utils.pii_redaction import redact_personal_numbers

# The most rows any lookup returns, whatever the model asks for, so a runaway answer
# cannot pull a table into the prompt.
MAX_ROWS = 25
DEFAULT_ROW_COUNT = 10
DEFAULT_ANNOUNCEMENT_COUNT = 5
ANNOUNCEMENT_PREVIEW_CHARACTERS = 200
STATEWIDE_ANNOUNCEMENT_SCOPE = "state"
ACTIVE_TASK_STATUSES = (IssueStatus.ASSIGNED, IssueStatus.IN_PROGRESS)
WEEKDAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
# Hex digits and dashes, at least four: the start of an issue's UUID as listings show it.
_ISSUE_ID_PREFIX = re.compile(r"[0-9a-f-]{4,36}")

NO_SUCH_ISSUE = "No such issue, or it is outside what you can access."


class NoArguments(BaseModel):
    """A lookup that takes no arguments."""


class RowCountArguments(BaseModel):
    limit: int = Field(DEFAULT_ROW_COUNT, description=f"How many to return, at most {MAX_ROWS}.")


class AnnouncementArguments(BaseModel):
    limit: int = Field(
        DEFAULT_ANNOUNCEMENT_COUNT, description=f"How many to return, at most {MAX_ROWS}."
    )


class ListIssuesArguments(BaseModel):
    status: str = Field(
        "",
        description="Only issues in this status: open, assigned, in_progress, resolved or "
        "closed. Leave empty for every status.",
    )
    limit: int = Field(DEFAULT_ROW_COUNT, description=f"How many to return, at most {MAX_ROWS}.")


class IssueDetailArguments(BaseModel):
    issue_id_prefix: str = Field(
        ..., description="The issue's full ID, or the first 8 characters shown in a listing."
    )


@dataclass(frozen=True)
class ChatTool:
    """One lookup the assistant may call: its name, what it does, its arguments and its code."""

    name: str
    description: str
    args_schema: type[BaseModel]
    function: Callable[..., str]

    def invoke(self, arguments: Optional[dict[str, Any]] = None) -> str:
        """Run the lookup with ``arguments`` checked against ``args_schema``; bad input is answered."""
        try:
            parsed = self.args_schema.model_validate(arguments or {})
        except ValidationError:
            return f"Those arguments do not fit {self.name}."
        return self.function(**parsed.model_dump())


def _row_count(limit: int) -> int:
    return max(1, min(limit, MAX_ROWS))


def _local_time(moment: Any, pattern: str) -> str:
    # Any, not datetime: the reward and announcement models still declare legacy Columns.
    return moment.astimezone(local_tz()).strftime(pattern)


def _summarise_issue(issue: Issue) -> str:
    """One line about an issue, without the reporter's identity."""
    line = (
        f"- {str(issue.id)[:8]} | {issue.issue_type} | status={issue.status} "
        f"| priority={issue.priority} | ward={issue.ward or 'unknown'} "
        f"| reported {_local_time(issue.created_at, '%d %b %Y')}"
    )
    if issue.resolved_at:
        line += f" | resolved {_local_time(issue.resolved_at, '%d %b %Y')}"
    return line


def describe_issue(db: Session, user: User, issue_id_prefix: str) -> Optional[str]:
    """Every detail of one issue ``user`` may list, by ID or ID prefix; None if out of reach.

    The description and resolution notes are citizen and worker text, so personal numbers
    in them are removed before the result can reach a model.
    """
    prefix = issue_id_prefix.strip().lower()
    if not _ISSUE_ID_PREFIX.fullmatch(prefix):
        return None
    issue = scoped_issue_query(db, user).filter(cast(Issue.id, String).like(f"{prefix}%")).first()
    if issue is None:
        return None

    days_open = (now_utc() - issue.created_at).days
    resolved = _local_time(issue.resolved_at, "%d %b %Y %H:%M") if issue.resolved_at else "not yet"
    escalated = f"yes, level {issue.escalation_level}" if issue.is_escalated else "no"
    assigned = "yes" if issue.assigned_worker_id else "not yet"
    notes = redact_personal_numbers(issue.resolution_notes) if issue.resolution_notes else "none"
    return (
        f"ID: {issue.id}\n"
        f"Type: {issue.issue_type}\n"
        f"Status: {issue.status}\n"
        f"Priority: {issue.priority}\n"
        f"Severity: {issue.severity}\n"
        f"Ward: {issue.ward or 'unknown'}\n"
        f"Description: {redact_personal_numbers(issue.description or '')}\n"
        f"Escalated: {escalated}\n"
        f"Worker assigned: {assigned}\n"
        f"Reported: {_local_time(issue.created_at, '%d %b %Y %H:%M')} ({days_open} days ago)\n"
        f"Resolved: {resolved}\n"
        f"Resolution notes: {notes}\n"
        f"Before photo: {'yes' if issue.before_photos else 'no'}\n"
        f"After photo: {'yes' if issue.after_photos else 'no'}"
    )


def build_tools(db: Session, user: User) -> list[ChatTool]:
    """The lookups for one request, each closed over the signed-in ``user``.

    ``user`` must be the authenticated user: every scope comes from it and from nowhere else.
    """

    def list_issues(status: str, limit: int) -> str:
        if status and status not in set(IssueStatus):
            return f"Unknown status {status!r}. Valid: {', '.join(IssueStatus)}."
        query = scoped_issue_query(db, user)
        if status:
            query = query.filter(Issue.status == status)
        issues = query.order_by(Issue.created_at.desc()).limit(_row_count(limit)).all()
        if not issues:
            return "No matching issues."
        return "\n".join(_summarise_issue(issue) for issue in issues)

    def issue_counts_by_status() -> str:
        scoped = scoped_issue_query(db, user).subquery()
        counts = db.query(scoped.c.status, func.count()).group_by(scoped.c.status).all()
        if not counts:
            return "No issues in scope."
        return "\n".join(f"{status}: {count}" for status, count in counts)

    def issue_counts_by_type() -> str:
        scoped = scoped_issue_query(db, user).subquery()
        counts = (
            db.query(scoped.c.issue_type, func.count())
            .group_by(scoped.c.issue_type)
            .order_by(func.count().desc())
            .all()
        )
        if not counts:
            return "No issues in scope."
        return "\n".join(f"{issue_type}: {count}" for issue_type, count in counts)

    def issue_detail(issue_id_prefix: str) -> str:
        return describe_issue(db, user, issue_id_prefix) or NO_SUCH_ISSUE

    def my_rewards() -> str:
        total_points = (
            db.query(func.coalesce(func.sum(RewardTransaction.points), 0))
            .filter(RewardTransaction.user_id == user.id)
            .scalar()
        )
        badge_keys = [
            badge_key
            for (badge_key,) in db.query(UserBadge.badge_key)
            .filter(UserBadge.user_id == user.id)
            .order_by(UserBadge.earned_at)
            .all()
        ]
        return f"Points: {total_points}\nBadges: {', '.join(badge_keys) or 'none yet'}"

    def my_recent_points(limit: int) -> str:
        transactions = (
            db.query(RewardTransaction)
            .filter(RewardTransaction.user_id == user.id)
            .order_by(RewardTransaction.created_at.desc())
            .limit(_row_count(limit))
            .all()
        )
        if not transactions:
            return "No point activity yet."
        return "\n".join(
            f"{_local_time(transaction.created_at, '%d %b %Y')}: {transaction.points:+d} "
            f"({transaction.event_type})"
            for transaction in transactions
        )

    def my_announcements(limit: int) -> str:
        # Statewide announcements, plus those for the user's own ward, taluka or district.
        audiences = [Announcement.scope == STATEWIDE_ANNOUNCEMENT_SCOPE]
        if user.ward_id:
            audiences.append(Announcement.ward_id == user.ward_id)
        if user.taluka_id:
            audiences.append(Announcement.taluka_id == user.taluka_id)
        if user.district_id:
            audiences.append(Announcement.district_id == user.district_id)
        announcements = (
            db.query(Announcement)
            .filter(
                (Announcement.expires_at.is_(None)) | (Announcement.expires_at > now_utc()),
                or_(*audiences),
            )
            .order_by(Announcement.created_at.desc())
            .limit(_row_count(limit))
            .all()
        )
        if not announcements:
            return "No current announcements for your area."
        return "\n".join(
            f"[{_local_time(announcement.created_at, '%d %b')}] {announcement.title}: "
            f"{announcement.body[:ANNOUNCEMENT_PREVIEW_CHARACTERS]}"
            for announcement in announcements
        )

    def my_shifts() -> str:
        if user.role != UserRole.WORKER:
            return "Shifts apply to field workers only."
        shifts = (
            db.query(WorkerShift)
            .filter(WorkerShift.worker_id == user.id, WorkerShift.is_active.is_(True))
            .order_by(WorkerShift.day_of_week)
            .all()
        )
        if not shifts:
            return "No shifts configured."
        return "\n".join(
            f"{WEEKDAY_NAMES[shift.day_of_week]}: {shift.start_time}–{shift.end_time}"
            for shift in shifts
        )

    def team_workload() -> str:
        if user.role not in ADMIN_ROLES:
            return "That information is available to administrators only."
        scoped = scoped_issue_query(db, user).subquery()
        workloads = (
            db.query(User.name, func.count(scoped.c.id))
            .select_from(User)
            .outerjoin(
                scoped,
                (scoped.c.assigned_worker_id == User.id)
                & (scoped.c.status.in_(ACTIVE_TASK_STATUSES)),
            )
            .filter(User.role == UserRole.WORKER, User.is_active.is_(True))
            # The worker list is scoped as well as the counts; otherwise a ward admin sees
            # every worker in the state, most with zero tasks.
            .filter(*user_scope_filter(user))
            .group_by(User.id, User.name)
            .order_by(func.count(scoped.c.id).desc())
            .limit(MAX_ROWS)
            .all()
        )
        if not workloads:
            return "No active workers in your jurisdiction."
        return "\n".join(
            f"{name or 'unnamed'}: {task_count} active task(s)" for name, task_count in workloads
        )

    return [
        ChatTool(
            "list_issues",
            "List the civic issues the current user can see, newest first.",
            ListIssuesArguments,
            list_issues,
        ),
        ChatTool(
            "issue_counts_by_status",
            "Count the civic issues the current user can see, grouped by status.",
            NoArguments,
            issue_counts_by_status,
        ),
        ChatTool(
            "issue_counts_by_type",
            "Count the civic issues the current user can see, grouped by issue type.",
            NoArguments,
            issue_counts_by_type,
        ),
        ChatTool(
            "issue_detail",
            "Get every detail of one issue by its ID or the first 8 characters of it.",
            IssueDetailArguments,
            issue_detail,
        ),
        ChatTool(
            "my_rewards",
            "Get the current user's own reward points total and earned badges.",
            NoArguments,
            my_rewards,
        ),
        ChatTool(
            "my_recent_points",
            "List the current user's own recent point transactions.",
            RowCountArguments,
            my_recent_points,
        ),
        ChatTool(
            "my_announcements",
            "List official announcements for the current user's area, newest first.",
            AnnouncementArguments,
            my_announcements,
        ),
        ChatTool(
            "my_shifts",
            "List the current user's own work shifts. Only field workers have shifts.",
            NoArguments,
            my_shifts,
        ),
        ChatTool(
            "team_workload",
            "Show how many active tasks each worker in the administrator's area is carrying. "
            "Administrators only.",
            NoArguments,
            team_workload,
        ),
    ]

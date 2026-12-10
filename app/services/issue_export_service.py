"""Issues in an admin's area as a CSV file.

- A cell that starts like a spreadsheet formula (``=``, ``+``, ``-``, ``@``, tab or carriage
  return) gets a leading apostrophe. Descriptions and addresses are written by citizens, and
  ``=HYPERLINK(...)`` in one ran as a formula when the admin opened the file.
- At most ``EXPORT_MAX_ROWS`` rows, newest first; ``is_truncated`` says when there were more.
"""

import csv
import io
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import IssueStatus
from app.core.logger import get_logger
from app.core.time import now_utc
from app.models.issue_model import Issue
from app.models.user_model import User
from app.repositories.admin_issue_repository import AdminIssueRepository

logger = get_logger(__name__)

EXPORT_MAX_ROWS = 50_000
EXPORT_BATCH_ROWS = 500
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
EXPORT_COLUMNS = (
    "id",
    "issue_type",
    "severity",
    "priority",
    "status",
    "department",
    "ward",
    "address",
    "description",
    "upvote_count",
    "is_escalated",
    "is_blocked",
    "created_at",
    "resolved_at",
)


@dataclass(frozen=True)
class IssueExport:
    csv_text: str
    row_count: int
    is_truncated: bool


def neutralise_formula(text: Optional[str]) -> str:
    """The text as a spreadsheet shows it, never as a formula it runs."""
    if not text:
        return ""
    return f"'{text}" if text.startswith(FORMULA_PREFIXES) else text


def _iso(moment: Optional[datetime]) -> str:
    return moment.isoformat() if moment else ""


def _row(issue: Issue) -> list[Any]:
    return [
        str(issue.id),
        neutralise_formula(issue.issue_type),
        issue.severity,
        issue.priority,
        issue.status,
        neutralise_formula(issue.department),
        neutralise_formula(issue.ward),
        neutralise_formula(issue.address),
        neutralise_formula((issue.description or "").replace("\n", " ")),
        issue.upvote_count,
        issue.is_escalated,
        issue.is_blocked,
        _iso(issue.created_at),
        _iso(issue.resolved_at),
    ]


async def export_issues(
    session: AsyncSession,
    admin: User,
    *,
    days: int,
    status: Optional[IssueStatus] = None,
    issue_type: Optional[str] = None,
    ward: Optional[str] = None,
) -> IssueExport:
    statement = AdminIssueRepository(session).select_for_export(
        admin,
        since=now_utc() - timedelta(days=days),
        status=status,
        issue_type=issue_type,
        ward=ward,
    )
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(EXPORT_COLUMNS)
    row_count = 0
    is_truncated = False
    issues = await session.stream_scalars(
        statement.limit(EXPORT_MAX_ROWS + 1).execution_options(yield_per=EXPORT_BATCH_ROWS)
    )
    async for issue in issues:
        if row_count == EXPORT_MAX_ROWS:
            is_truncated = True
            break
        writer.writerow(_row(issue))
        row_count += 1
    await issues.close()
    logger.info("Admin %s exported %d issue(s), truncated=%s", admin.id, row_count, is_truncated)
    return IssueExport(csv_text=output.getvalue(), row_count=row_count, is_truncated=is_truncated)

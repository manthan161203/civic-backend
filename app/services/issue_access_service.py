"""Who may read which issue: the one place that answers it.

Every issue read by a worker or an admin goes through here, so a scoped admin
cannot reach another jurisdiction through a side endpoint (timeline, disputes,
squads, the chat context) that forgot the check its main endpoint has.

The rules are written once, as functions that narrow any statement with a
``.filter`` method: a legacy ``Query`` on the sync session, or a ``select()``
for the async repositories.
"""

import uuid
from typing import TypeVar

from sqlalchemy.orm import Query, Session

from app.constants.enums import UserRole
from app.core.deps import apply_admin_scope
from app.core.exceptions import AuthorizationError, ResourceNotFoundError
from app.models.issue_model import Issue
from app.models.user_model import User

StatementT = TypeVar("StatementT")

PUBLIC_READER_ROLES = (UserRole.CITIZEN, UserRole.WORKER)


def restrict_to_listable_issues(statement: StatementT, user: User) -> StatementT:
    """The issues ``user`` may list.

    Citizens list the issues they reported and workers the ones assigned to (or
    reported by) them. Admins get their geographic scope: everything for the
    super-admin, nothing for a scoped admin with no scope assigned (fails closed).
    Deleted issues are never included.
    """
    statement = statement.filter(Issue.is_deleted.is_(False))  # type: ignore[attr-defined]
    if user.role == UserRole.CITIZEN:
        return statement.filter(Issue.reporter_id == user.id)  # type: ignore[attr-defined]
    if user.role == UserRole.WORKER:
        return statement.filter(  # type: ignore[attr-defined]
            (Issue.assigned_worker_id == user.id) | (Issue.reporter_id == user.id)
        )
    return apply_admin_scope(statement, user, Issue)


def restrict_to_readable_issues(statement: StatementT, user: User) -> StatementT:
    """The issues ``user`` may open, before the worker check in ``ensure_worker_may_read``.

    Reading is wider than listing for citizens: any citizen may open any issue,
    because issues are public on the map. Admins may open only issues inside
    their scope; one outside it is simply not found, so ids cannot be probed.
    """
    statement = statement.filter(Issue.is_deleted.is_(False))  # type: ignore[attr-defined]
    if user.role in PUBLIC_READER_ROLES:
        return statement
    return apply_admin_scope(statement, user, Issue)


def can_read_internal_comments(user: User) -> bool:
    """Internal notes on an issue are for staff (workers and admins), never citizens."""
    return user.role != UserRole.CITIZEN


def ensure_worker_may_read(issue: Issue, user: User) -> None:
    """Workers may open only the issues assigned to them (403 otherwise)."""
    if user.role == UserRole.WORKER and issue.assigned_worker_id != user.id:
        raise AuthorizationError("read", "an issue that is not assigned to you")


def scoped_issue_query(db: Session, user: User) -> Query:
    """Sync ``Issue`` query of what ``user`` may list, for the legacy routes."""
    return restrict_to_listable_issues(db.query(Issue), user)


def get_readable_issue_or_404(db: Session, issue_id: uuid.UUID, user: User) -> Issue:
    """Sync: one issue ``user`` may read, or 404 / 403, for the legacy routes."""
    issue = restrict_to_readable_issues(db.query(Issue).filter(Issue.id == issue_id), user).first()
    if issue is None:
        raise ResourceNotFoundError("Issue", issue_id)
    ensure_worker_may_read(issue, user)
    return issue

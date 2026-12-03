"""Who may read which issue: the one place that answers it.

Every issue read by a worker or an admin goes through here, so a scoped admin
cannot reach another jurisdiction through a side endpoint (timeline, disputes,
squads, the chat context) that forgot the check its main endpoint has.
"""

import uuid

from sqlalchemy.orm import Query, Session

from app.core.deps import apply_admin_scope
from app.core.exceptions import AuthorizationError, ResourceNotFoundError
from app.models.issue import Issue
from app.models.user import User


def scoped_issue_query(db: Session, user: User) -> Query:
    """Base ``Issue`` query limited to the issues ``user`` may list.

    Citizens list the issues they reported and workers the ones assigned to (or
    reported by) them. Admins get their geographic scope: everything for the
    super-admin, nothing for a scoped admin with no scope assigned (fails closed).
    Deleted issues are never included.
    """
    query = db.query(Issue).filter(Issue.is_deleted.is_(False))
    if user.role == "citizen":
        return query.filter(Issue.reporter_id == user.id)
    if user.role == "worker":
        return query.filter((Issue.assigned_worker_id == user.id) | (Issue.reporter_id == user.id))
    return apply_admin_scope(query, user, Issue)


def get_readable_issue_or_404(db: Session, issue_id: uuid.UUID, user: User) -> Issue:
    """Return one issue that ``user`` may read, or raise.

    Reading is wider than listing for citizens: any citizen may open any issue,
    because issues are public on the map. Workers may open only issues assigned
    to them. Admins may open only issues inside their scope, and an issue outside
    it answers 404 so the caller cannot probe which ids exist.

    Raises:
        ResourceNotFoundError: the issue does not exist, is deleted, or is
            outside an admin's scope (404).
        AuthorizationError: a worker who is not assigned to it (403).
    """
    query = db.query(Issue).filter(Issue.id == issue_id, Issue.is_deleted.is_(False))
    if user.role not in ("citizen", "worker"):
        query = apply_admin_scope(query, user, Issue)
    issue = query.first()
    if issue is None:
        raise ResourceNotFoundError("Issue", issue_id)
    if user.role == "worker" and issue.assigned_worker_id != user.id:
        raise AuthorizationError("read", "an issue that is not assigned to you")
    return issue

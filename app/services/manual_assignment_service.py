"""The one rule for an admin giving an issue to a worker by hand.

Used by the assign route, bulk assign and ``PATCH /issues/{id}`` with ``assigned_worker_id``.
The worker must be an active worker inside the admin's area, online and taking work, must not
have turned this issue down, and must have fewer than ``ADMIN_ASSIGNMENT_TASK_LIMIT`` open
tasks. A resolved or closed issue is reopened first, never assigned.
"""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.issues import FINISHED_ISSUE_STATUSES
from app.core.exceptions import AuthorizationError, InvalidRequestError, ResourceNotFoundError
from app.models.issue_model import Issue
from app.models.user_model import User
from app.repositories.admin_issue_repository import AdminIssueRepository
from app.repositories.user_repository import UserRepository

ADMIN_ASSIGNMENT_TASK_LIMIT = 100


async def get_assignable_worker(session: AsyncSession, admin: User, worker_id: uuid.UUID) -> User:
    """An active worker inside the admin's area who is online and taking work."""
    users = UserRepository(session)
    worker = await users.find_active_worker(worker_id)
    if worker is None:
        raise ResourceNotFoundError("Worker", worker_id)
    if not await users.is_inside_scope_of(worker_id, admin):
        raise AuthorizationError("assign", "a worker outside your area")
    if not worker.is_online:
        raise InvalidRequestError("Worker is offline (not connected)")
    if not worker.is_available:
        raise InvalidRequestError("Worker is not accepting new assignments")
    return worker


def was_refused_by(issue: Issue, worker_id: uuid.UUID) -> bool:
    return str(worker_id) in {str(refused_by) for refused_by in issue.rejected_by_ids or []}


async def ensure_assignable(
    session: AsyncSession, admin: User, issue: Issue, worker_id: uuid.UUID
) -> None:
    """Raise unless ``admin`` may give the locked ``issue`` to ``worker_id`` right now."""
    if issue.status in FINISHED_ISSUE_STATUSES:
        raise InvalidRequestError("A resolved or closed issue cannot be assigned; reopen it first")
    await get_assignable_worker(session, admin, worker_id)
    if was_refused_by(issue, worker_id):
        raise InvalidRequestError("This worker previously rejected this issue")
    active_tasks = await AdminIssueRepository(session).count_active_tasks(worker_id)
    if active_tasks >= ADMIN_ASSIGNMENT_TASK_LIMIT and issue.assigned_worker_id != worker_id:
        raise InvalidRequestError(
            f"Worker has {active_tasks} active tasks (limit: {ADMIN_ASSIGNMENT_TASK_LIMIT})"
        )

"""An admin's work on the issues in their area: list, assign, escalate, delete, unblock.

- Every change takes the issue's row lock and works only on a live issue inside the
  admin's area; anything else is not found, so ids cannot be probed. The legacy routes
  read without a lock and could change deleted issues.
- Assigning and reassigning are one rule (they were two, and differed): an unfinished
  issue, and an active worker inside the admin's area who is online, available, below
  ``ADMIN_ASSIGNMENT_TASK_LIMIT`` and has not turned this issue down. A resolved or closed
  issue used to be pulled back to "assigned" with its resolution left in place.
- Unblocking, one or many, tells each worker; the bulk route told nobody, and the single
  route and the reply to a block had no message templates, so they answered 500 after
  saving.
"""

import uuid
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import IssueStatus
from app.constants.issues import FINISHED_ISSUE_STATUSES
from app.core.exceptions import (
    AuthorizationError,
    InvalidRequestError,
    ResourceNotFoundError,
)
from app.core.logger import get_logger
from app.core.pagination import PageParams, build_page
from app.core.time import now_utc
from app.models.issue_model import Issue
from app.models.user_model import User
from app.repositories.admin_issue_repository import AdminIssueFilters, AdminIssueRepository
from app.repositories.issue_repository import IssueRepository
from app.repositories.user_repository import UserRepository
from app.schemas.admin_issue_schemas import (
    AdminScopeResponse,
    BlockResponseRequest,
    BulkUnblockResponse,
)
from app.schemas.api_response_schemas import PageResponse
from app.schemas.issue_schemas import IssueAdminResponse
from app.services.issue_command_service import lock_live_issue, notify_about_issue, set_issue_status

logger = get_logger(__name__)

# Above this many open tasks a worker cannot be given another by hand. Auto-assignment
# stops at geo_service.MAX_ACTIVE_TASKS; an admin may go further on purpose.
ADMIN_ASSIGNMENT_TASK_LIMIT = 100
SECONDS_PER_HOUR = 3600
NOTIFICATION_TEXT_LENGTH = 150
SINGLE_UNBLOCK = "unblock"
BULK_UNBLOCK = "bulk_unblock"


def _to_admin_response(issue: Issue) -> IssueAdminResponse:
    return IssueAdminResponse.model_validate(issue)


async def _lock_issue_in_scope(session: AsyncSession, issue_id: uuid.UUID, admin: User) -> Issue:
    issue = await lock_live_issue(session, issue_id)
    if issue is None or not await IssueRepository(session).is_within_admin_scope(issue_id, admin):
        raise ResourceNotFoundError("Issue", issue_id)
    return issue


async def _respond(session: AsyncSession, issue_id: uuid.UUID) -> IssueAdminResponse:
    issue = await IssueRepository(session).find_with_people(issue_id)
    if issue is None:
        raise ResourceNotFoundError("Issue", issue_id)
    return _to_admin_response(issue)


# ── Reads ─────────────────────────────────────────────────────────────────────


async def list_issues(
    session: AsyncSession, admin: User, filters: AdminIssueFilters, page: PageParams
) -> PageResponse[IssueAdminResponse]:
    repository = AdminIssueRepository(session)
    issues, total = await repository.list_page(
        repository.select_in_scope(admin, filters), offset=page.offset, limit=page.size
    )
    return build_page([_to_admin_response(issue) for issue in issues], total, page)


async def list_blocked(
    session: AsyncSession, admin: User, *, offset: int, limit: int
) -> tuple[list[IssueAdminResponse], int]:
    """Blocked issues in the admin's area, longest blocked first, with how long in hours."""
    repository = AdminIssueRepository(session)
    issues, total = await repository.list_page(
        repository.select_blocked_in_scope(admin), offset=offset, limit=limit
    )
    now = now_utc()
    responses = []
    for issue in issues:
        response = _to_admin_response(issue)
        if issue.blocked_at is not None:
            response.blocked_duration_hours = round(
                (now - issue.blocked_at).total_seconds() / SECONDS_PER_HOUR, 1
            )
        responses.append(response)
    return responses, total


async def get_scope(session: AsyncSession, admin: User) -> AdminScopeResponse:
    """The admin's ward, taluka and district by name; three lookups, where the legacy route
    loaded every district, taluka and ward in the state."""
    ward, taluka, district = await AdminIssueRepository(session).find_place_names(
        district_id=admin.district_id, taluka_id=admin.taluka_id, ward_id=admin.ward_id
    )
    return AdminScopeResponse(
        role=admin.role,
        district_id=district.id if district else None,
        district_name=district.name if district else None,
        taluka_id=taluka.id if taluka else None,
        taluka_name=taluka.name if taluka else None,
        ward_id=ward.id if ward else None,
        ward_name=ward.name if ward else None,
    )


# ── Changes ───────────────────────────────────────────────────────────────────


async def assign_worker(
    session: AsyncSession, admin: User, issue_id: uuid.UUID, worker_id: uuid.UUID
) -> IssueAdminResponse:
    """Give the issue to a worker by hand: a first assignment or a reassignment."""
    issue = await _lock_issue_in_scope(session, issue_id, admin)
    if issue.status in FINISHED_ISSUE_STATUSES:
        raise InvalidRequestError("A resolved or closed issue cannot be assigned; reopen it first")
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
    if str(worker_id) in {str(refused_by) for refused_by in issue.rejected_by_ids or []}:
        raise InvalidRequestError("This worker previously rejected this issue")
    active_tasks = await AdminIssueRepository(session).count_active_tasks(worker_id)
    if active_tasks >= ADMIN_ASSIGNMENT_TASK_LIMIT and issue.assigned_worker_id != worker_id:
        raise InvalidRequestError(
            f"Worker has {active_tasks} active tasks (limit: {ADMIN_ASSIGNMENT_TASK_LIMIT})"
        )

    previous_worker_id = issue.assigned_worker_id
    issue.assigned_worker_id = worker_id
    set_issue_status(issue, IssueStatus.ASSIGNED)
    await session.commit()
    logger.info(
        "Admin %s assigned issue %s to worker %s (was %s)",
        admin.id,
        issue_id,
        worker_id,
        previous_worker_id,
    )
    if previous_worker_id != worker_id:
        await notify_about_issue(
            session, "assignment", worker_id, "assignment", issue_id, notification_type="assignment"
        )
    return await _respond(session, issue_id)


async def escalate_issue(
    session: AsyncSession, admin: User, issue_id: uuid.UUID
) -> IssueAdminResponse:
    issue = await _lock_issue_in_scope(session, issue_id, admin)
    if issue.is_escalated:
        raise InvalidRequestError("Issue is already escalated")
    issue.is_escalated = True
    issue.escalated_at = now_utc()
    await session.commit()
    logger.info("Issue %s escalated by admin %s", issue_id, admin.id)
    return await _respond(session, issue_id)


async def delete_issue(session: AsyncSession, admin: User, issue_id: uuid.UUID) -> None:
    """Hide the issue everywhere; the row stays for the audit trail."""
    issue = await _lock_issue_in_scope(session, issue_id, admin)
    issue.is_deleted = True
    issue.deleted_at = now_utc()
    await session.commit()
    logger.info("Admin %s soft-deleted issue %s", admin.id, issue_id)


async def unblock_issue(
    session: AsyncSession, admin: User, issue_id: uuid.UUID, admin_notes: str
) -> IssueAdminResponse:
    issue = await _lock_issue_in_scope(session, issue_id, admin)
    if not issue.is_blocked:
        raise InvalidRequestError("Task is not blocked")
    issue.is_blocked = False
    issue.unblocked_at = now_utc()
    issue.unblocked_by_id = admin.id
    issue.admin_unblock_note = admin_notes
    issue.block_resolved_by = SINGLE_UNBLOCK
    worker_id = issue.assigned_worker_id
    await session.commit()
    logger.info("Admin %s unblocked issue %s", admin.id, issue_id)
    await _tell_worker_unblocked(session, issue_id, worker_id, admin_notes)
    return await _respond(session, issue_id)


async def respond_to_block(
    session: AsyncSession, admin: User, issue_id: uuid.UUID, request: BlockResponseRequest
) -> IssueAdminResponse:
    """A reply to the worker about their blocked task; the task stays blocked."""
    issue = await _lock_issue_in_scope(session, issue_id, admin)
    if not issue.is_blocked:
        raise InvalidRequestError("Task is not blocked")
    reply = f"[Admin Response from {admin.name or admin.id}]: {request.message}"
    if request.resources_provided:
        reply += f"\nResources provided: {request.resources_provided}"
    if request.can_proceed:
        reply += "\nYou can proceed with the task."
    issue.resolution_notes = (
        f"{issue.resolution_notes}\n{reply}" if issue.resolution_notes else reply
    )
    worker_id = issue.assigned_worker_id
    await session.commit()
    logger.info("Admin %s replied to the block on issue %s", admin.id, issue_id)
    await notify_about_issue(
        session,
        "block response",
        worker_id,
        "block_response",
        issue_id,
        notification_type="status_update",
        message=request.message[:NOTIFICATION_TEXT_LENGTH],
        proceed_note=" You can proceed with the task." if request.can_proceed else "",
    )
    return await _respond(session, issue_id)


async def unblock_many(
    session: AsyncSession, admin: User, issue_ids: list[uuid.UUID], admin_notes: str
) -> BulkUnblockResponse:
    """Unblock the blocked issues among ``issue_ids`` inside the admin's area, at once."""
    unique_ids = list(dict.fromkeys(issue_ids))
    unblocked = await AdminIssueRepository(session).unblock_many(
        admin, unique_ids, note=admin_notes, resolved_by=BULK_UNBLOCK, now=now_utc()
    )
    await session.commit()
    unblocked_ids = {issue_id for issue_id, _ in unblocked}
    logger.info("Admin %s bulk unblocked %d of %d tasks", admin.id, len(unblocked), len(unique_ids))
    for issue_id, worker_id in unblocked:
        await _tell_worker_unblocked(session, issue_id, worker_id, admin_notes)
    return BulkUnblockResponse(
        unblocked_count=len(unblocked),
        total_requested=len(unique_ids),
        errors=[
            f"{issue_id}: not found, not in your area, or not blocked"
            for issue_id in unique_ids
            if issue_id not in unblocked_ids
        ],
    )


async def _tell_worker_unblocked(
    session: AsyncSession, issue_id: uuid.UUID, worker_id: Optional[uuid.UUID], note: str
) -> None:
    await notify_about_issue(
        session,
        "unblocked",
        worker_id,
        "unblocked",
        issue_id,
        notification_type="status_update",
        admin_note=note[:NOTIFICATION_TEXT_LENGTH],
    )

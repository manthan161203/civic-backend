"""An admin's work on the issues in their area: list, assign, escalate, delete, unblock.

- Every change takes the issue's row lock and works only on a live issue inside the
  admin's area; anything else is not found, so ids cannot be probed. The legacy routes
  read without a lock and could change deleted issues.
- Assigning and reassigning are one rule (they were two, and differed): an unfinished
  issue, and an active worker inside the admin's area who is online, available, below
  ``ADMIN_ASSIGNMENT_TASK_LIMIT`` and has not turned this issue down. A resolved or closed
  issue used to be pulled back to "assigned" with its resolution left in place.
- A bulk action uses the same rules issue by issue (assign checks the worker once, then
  skips finished issues, issues the worker turned down, and any past the task limit); it
  skipped none of them, reached deleted issues, took a worker from anywhere and answered 500
  for an unknown priority. The auto-assign sweep answered 500 on every call.
- Unblocking, one or many, tells each worker; the bulk route told nobody, and the single
  route and the reply to a block had no message templates, so they answered 500 after
  saving. A reply that lets the worker proceed clears the block the same way.
- Giving a waiting issue its first worker tells the reporter too (``announce_assignment``).
"""

import uuid
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import IssueStatus
from app.constants.issues import FINISHED_ISSUE_STATUSES
from app.core.exceptions import (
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
from app.schemas.admin_issue_schemas import (
    AdminScopeResponse,
    AutoAssignOpenResponse,
    BlockResponseRequest,
    BulkIssueActionRequest,
    BulkIssueActionResponse,
    BulkUnblockResponse,
)
from app.schemas.api_response_schemas import PageResponse
from app.schemas.issue_schemas import IssueAdminResponse
from app.services.manual_assignment_service import (
    ADMIN_ASSIGNMENT_TASK_LIMIT,
    ensure_assignable,
    get_assignable_worker,
    was_refused_by,
)
from app.services.comment_service import add_staff_note
from app.services.issue_query_service import find_visible_latest_disputes
from app.services.issue_command_service import (
    announce_assignment,
    auto_assign_waiting_issue,
    lock_live_issue,
    notify_about_issue,
    set_issue_status,
)

logger = get_logger(__name__)

# Above this many open tasks a worker cannot be given another by hand. Auto-assignment
# stops at geo_service.MAX_ACTIVE_TASKS; an admin may go further on purpose.
SECONDS_PER_HOUR = 3600
NOTIFICATION_TEXT_LENGTH = 150
SINGLE_UNBLOCK = "unblock"
BULK_UNBLOCK = "bulk_unblock"
BLOCK_RESPONSE_UNBLOCK = "block_response"


def _to_admin_response(issue: Issue) -> IssueAdminResponse:
    return IssueAdminResponse.model_validate(issue)


async def lock_issue_in_scope(session: AsyncSession, issue_id: uuid.UUID, admin: User) -> Issue:
    """The live issue, row-locked, if it lies in the admin's area; 404 otherwise."""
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


async def get_issue(session: AsyncSession, admin: User, issue_id: uuid.UUID) -> IssueAdminResponse:
    """One issue as the admin list shows it, with its latest dispute; 404 outside the admin's
    area. The console could open only an issue on the list page it had loaded (C19)."""
    issue = await AdminIssueRepository(session).find_in_scope(admin, issue_id)
    if issue is None:
        raise ResourceNotFoundError("Issue", issue_id)
    response = _to_admin_response(issue)
    disputes = await find_visible_latest_disputes(session, [issue_id], admin)
    response.latest_dispute = disputes.get(issue_id)
    return response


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
    issue = await lock_issue_in_scope(session, issue_id, admin)
    await ensure_assignable(session, admin, issue, worker_id)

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
        await announce_assignment(
            session, issue_id, worker_id, is_first_assignment=previous_worker_id is None
        )
    return await _respond(session, issue_id)


async def act_on_many(
    session: AsyncSession, admin: User, request: BulkIssueActionRequest
) -> BulkIssueActionResponse:
    """Close, escalate, assign or reprioritise many issues; each follows the single-issue rule.

    Issues outside the admin's area, deleted, or already in the requested state are skipped.
    """
    repository = AdminIssueRepository(session)
    worker_id = request.worker_id
    active_tasks = 0
    if request.action == "assign":
        if worker_id is None:
            raise InvalidRequestError("worker_id is required for the assign action")
        await get_assignable_worker(session, admin, worker_id)
        active_tasks = await repository.count_active_tasks(worker_id)
    # (issue id, whether it had no worker before): the reporter hears only of a first one.
    newly_assigned: list[tuple[uuid.UUID, bool]] = []
    processed = 0
    for issue in await repository.lock_live_in_scope(admin, request.issue_ids):
        if request.action == "close":
            if issue.status == IssueStatus.CLOSED:
                continue
            set_issue_status(issue, IssueStatus.CLOSED)
        elif request.action == "escalate":
            if issue.is_escalated:
                continue
            issue.is_escalated = True
            issue.escalated_at = now_utc()
        elif request.action == "set_priority":
            if request.priority is None or issue.priority == request.priority:
                continue
            issue.priority = request.priority
        else:
            if (
                worker_id is None
                or issue.status in FINISHED_ISSUE_STATUSES
                or issue.assigned_worker_id == worker_id
                or was_refused_by(issue, worker_id)
                or active_tasks >= ADMIN_ASSIGNMENT_TASK_LIMIT
            ):
                continue
            is_first_assignment = issue.assigned_worker_id is None
            issue.assigned_worker_id = worker_id
            set_issue_status(issue, IssueStatus.ASSIGNED)
            active_tasks += 1
            newly_assigned.append((issue.id, is_first_assignment))
        processed += 1
    await session.commit()
    for issue_id, is_first_assignment in newly_assigned:
        await announce_assignment(
            session, issue_id, worker_id, is_first_assignment=is_first_assignment
        )
    logger.info(
        "Admin %s bulk %s: %d of %d issue(s) changed",
        admin.id,
        request.action,
        processed,
        len(request.issue_ids),
    )
    return BulkIssueActionResponse(
        processed=processed, skipped=len(set(request.issue_ids)) - processed
    )


async def auto_assign_open(
    session: AsyncSession, admin: User, limit: int
) -> AutoAssignOpenResponse:
    """Route up to ``limit`` open, unassigned issues in the admin's area, escalated first.

    Each issue is its own transaction, so a failure part way leaves the earlier ones
    assigned and says so. Admins are not alerted per issue that found no worker: the
    count comes back here.
    """
    repository = AdminIssueRepository(session)
    total_open = await repository.count_waiting_in_scope(admin)
    issue_ids = await repository.list_waiting_ids_in_scope(admin, limit)
    assigned = 0
    for issue_id in issue_ids:
        if await auto_assign_waiting_issue(
            session,
            issue_id,
            description="admin auto-assign sweep",
            notify_admins_if_unassigned=False,
        ):
            assigned += 1
    logger.info(
        "Admin %s auto-assign sweep: %d of %d assigned, %d open",
        admin.id,
        assigned,
        len(issue_ids),
        total_open,
    )
    return AutoAssignOpenResponse(
        assigned=assigned, skipped=len(issue_ids) - assigned, total_open=total_open
    )


async def escalate_issue(
    session: AsyncSession, admin: User, issue_id: uuid.UUID
) -> IssueAdminResponse:
    issue = await lock_issue_in_scope(session, issue_id, admin)
    if issue.is_escalated:
        raise InvalidRequestError("Issue is already escalated")
    issue.is_escalated = True
    issue.escalated_at = now_utc()
    await session.commit()
    logger.info("Issue %s escalated by admin %s", issue_id, admin.id)
    return await _respond(session, issue_id)


async def delete_issue(session: AsyncSession, admin: User, issue_id: uuid.UUID) -> None:
    """Hide the issue everywhere; the row stays for the audit trail."""
    issue = await lock_issue_in_scope(session, issue_id, admin)
    issue.is_deleted = True
    issue.deleted_at = now_utc()
    await session.commit()
    logger.info("Admin %s soft-deleted issue %s", admin.id, issue_id)


def _clear_block(issue: Issue, admin: User, note: str, resolved_by: str) -> None:
    """Lift the block on a locked issue, recording who did it, when, how and why."""
    issue.is_blocked = False
    issue.unblocked_at = now_utc()
    issue.unblocked_by_id = admin.id
    issue.admin_unblock_note = note
    issue.block_resolved_by = resolved_by


async def unblock_issue(
    session: AsyncSession, admin: User, issue_id: uuid.UUID, admin_notes: str
) -> IssueAdminResponse:
    issue = await lock_issue_in_scope(session, issue_id, admin)
    if not issue.is_blocked:
        raise InvalidRequestError("Task is not blocked")
    _clear_block(issue, admin, admin_notes, SINGLE_UNBLOCK)
    worker_id = issue.assigned_worker_id
    await session.commit()
    logger.info("Admin %s unblocked issue %s", admin.id, issue_id)
    await _tell_worker_unblocked(session, issue_id, worker_id, admin_notes)
    return await _respond(session, issue_id)


async def respond_to_block(
    session: AsyncSession, admin: User, issue_id: uuid.UUID, request: BlockResponseRequest
) -> IssueAdminResponse:
    """A reply to the worker about their blocked task.

    The reply is an internal comment, for the worker and the admins: it was appended to
    ``resolution_notes``, which every citizen reads (B52). "Yes, they can proceed" clears the
    block the way unblocking does; the task used to stay blocked (B46). Otherwise it stays
    blocked.
    """
    issue = await lock_issue_in_scope(session, issue_id, admin)
    if not issue.is_blocked:
        raise InvalidRequestError("Task is not blocked")
    reply = request.message.strip()
    if request.resources_provided:
        reply += f"\nResources provided: {request.resources_provided.strip()}"
    add_staff_note(session, issue_id, admin.id, reply)
    if request.can_proceed:
        _clear_block(issue, admin, reply, BLOCK_RESPONSE_UNBLOCK)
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

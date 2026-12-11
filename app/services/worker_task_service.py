"""A worker's tasks: list them, accept, reject, block and resolve one, and the day's numbers.

- A task is a live issue assigned to the worker; a deleted issue is never one (the worker
  routes used to list and change deleted issues).
- Every change takes the issue's row lock; a lock that times out is a 409.
- Resolving goes through ``announce_resolution``, the same points and messages as a
  resolution through PATCH, which used to pay nobody (B21).
- Escalations, blocked tasks and poor resolutions alert the admins over the issue's ward,
  not only the super admins.
"""

import asyncio
import uuid
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import IssueStatus
from app.core.config import settings
from app.core.exceptions import (
    ConflictError,
    InvalidRequestError,
    ResourceNotFoundError,
    ValidationError,
)
from app.core.logger import get_logger
from app.core.pagination import PageParams, build_page
from app.core.time import local_tz, now_utc
from app.models.issue_model import Issue
from app.models.user_model import User
from app.repositories.issue_repository import IssueRepository
from app.repositories.worker_task_repository import ACTIVE_TASK_STATUSES, WorkerTaskRepository
from app.schemas.api_response_schemas import PageResponse
from app.schemas.issue_schemas import IssueResponse
from app.schemas.worker_task_schemas import WorkerTaskStatsResponse
from app.services.comment_service import add_staff_note
from app.services.issue_command_service import (
    UploadedPhoto,
    alert_admins_over_issue,
    announce_resolution,
    announce_work_started,
    lock_live_issue,
    notify_about_issue,
    reassign_reopened_issue,
    respond_with_issue,
    set_issue_status,
)
from app.services.issue_query_service import to_issue_responses
from app.utils.photo_validation import validate_photo_file

logger = get_logger(__name__)

SHORT_ID_LENGTH = 8
# A worker holds at most a handful of tasks; this only bounds a broken account.
ACTIVE_TASKS_LISTED = 100
# The third rejection escalates the issue to the admins over its ward.
REJECTIONS_BEFORE_ESCALATION = 3
POOR_RESOLUTION_QUALITY = "poor"


async def _lock_own_task(session: AsyncSession, issue_id: uuid.UUID, worker: User) -> Issue:
    issue = await lock_live_issue(session, issue_id)
    if issue is None or issue.assigned_worker_id != worker.id:
        raise ResourceNotFoundError("Task", issue_id)
    return issue


# ── Reads ─────────────────────────────────────────────────────────────────────


async def list_active_tasks(session: AsyncSession, worker: User) -> list[IssueResponse]:
    """Assigned and in-progress tasks, most severe first, then oldest first."""
    tasks = await WorkerTaskRepository(session).list_active(worker.id, limit=ACTIVE_TASKS_LISTED)
    return await to_issue_responses(IssueRepository(session), tasks, worker)


async def list_task_history(
    session: AsyncSession, worker: User, page: PageParams, *, status: Optional[IssueStatus] = None
) -> PageResponse[IssueResponse]:
    """Tasks in ``status``, or the finished ones when no status is given; latest first."""
    repository = WorkerTaskRepository(session)
    tasks, total = await repository.list_page(
        repository.select_history(worker.id, status), offset=page.offset, limit=page.size
    )
    return build_page(
        await to_issue_responses(IssueRepository(session), tasks, worker), total, page
    )


async def get_today_stats(session: AsyncSession, worker: User) -> WorkerTaskStatsResponse:
    """Today runs from local midnight, the same day the worker sees on their phone."""
    local_midnight = (
        now_utc().astimezone(local_tz()).replace(hour=0, minute=0, second=0, microsecond=0)
    )
    repository = WorkerTaskRepository(session)
    assigned, completed, pending = await repository.count_today(worker.id, local_midnight)
    average = await repository.average_rating(worker.id)
    return WorkerTaskStatsResponse(
        tasks_assigned_today=assigned,
        tasks_completed_today=completed,
        tasks_pending=pending,
        avg_rating=round(average, 2) if average is not None else None,
        is_online=bool(worker.is_online),
        is_available=bool(worker.is_available),
    )


# ── Changes ───────────────────────────────────────────────────────────────────


async def accept_task(session: AsyncSession, worker: User, issue_id: uuid.UUID) -> IssueResponse:
    """Start work on an assigned task. Accepting one already in progress changes nothing."""
    issue = await _lock_own_task(session, issue_id, worker)
    if issue.status not in ACTIVE_TASK_STATUSES:
        raise InvalidRequestError("Task cannot be accepted in its current state")
    is_starting = issue.status == IssueStatus.ASSIGNED
    set_issue_status(issue, IssueStatus.IN_PROGRESS)
    await session.commit()
    logger.info("Worker %s accepted task %s", worker.id, issue_id)

    if is_starting:
        await announce_work_started(session, issue_id)
    return await respond_with_issue(session, issue_id, worker)


async def reject_task(
    session: AsyncSession, worker: User, issue_id: uuid.UUID, reason: Optional[str]
) -> IssueResponse:
    """Hand the task back: it opens again and goes to the best worker who has not refused it."""
    issue = await _lock_own_task(session, issue_id, worker)
    if issue.status not in ACTIVE_TASK_STATUSES:
        raise InvalidRequestError("Task cannot be rejected in its current state")

    refused_by = list(issue.rejected_by_ids or [])
    if str(worker.id) not in refused_by:
        refused_by.append(str(worker.id))
    issue.rejected_by_ids = refused_by
    issue.assigned_worker_id = None
    set_issue_status(issue, IssueStatus.OPEN)
    issue.reassignment_count = (issue.reassignment_count or 0) + 1
    # Staff only: the reason went into resolution_notes, which every citizen reads (B52).
    rejection_note = "Handed this task back."
    if reason and reason.strip():
        rejection_note = f"Handed this task back: {reason.strip()}"
    add_staff_note(session, issue_id, worker.id, rejection_note)
    is_newly_escalated = (
        issue.reassignment_count >= REJECTIONS_BEFORE_ESCALATION and not issue.is_escalated
    )
    if is_newly_escalated:
        issue.is_escalated = True
        issue.escalated_at = now_utc()
    ward_id = issue.ward_id
    reporter_id = issue.reporter_id
    await session.commit()
    logger.info("Worker %s rejected task %s", worker.id, issue_id)

    if is_newly_escalated:
        await alert_admins_over_issue(
            session, "escalation after rejections", issue_id, ward_id, "escalation"
        )
    # The reporter hears of the handover once, from the "rejection" notice below.
    await reassign_reopened_issue(session, issue_id, should_tell_reporter=False)
    await notify_about_issue(
        session, "rejection", reporter_id, "rejection", issue_id, notification_type="status_update"
    )
    return await respond_with_issue(session, issue_id, worker)


async def block_task(
    session: AsyncSession, worker: User, issue_id: uuid.UUID, reason: str
) -> IssueResponse:
    """Mark the task blocked (it stays in progress) and tell the admins over its ward."""
    issue = await _lock_own_task(session, issue_id, worker)
    if issue.status not in ACTIVE_TASK_STATUSES:
        raise InvalidRequestError("Task must be assigned or in progress to block")
    issue.is_blocked = True
    issue.blocked_reason = reason
    issue.blocked_at = now_utc()
    issue.blocked_by_id = worker.id
    set_issue_status(issue, IssueStatus.IN_PROGRESS)
    ward_id = issue.ward_id
    await session.commit()
    logger.info("Worker %s blocked task %s", worker.id, issue_id)

    await alert_admins_over_issue(
        session, "blocked task", issue_id, ward_id, "blocked", reason=reason
    )
    return await respond_with_issue(session, issue_id, worker)


async def _check_resolution(
    before_photo_urls: list[str], after_bytes: bytes, after_mime_type: str, worker_id: uuid.UUID
) -> dict:
    from app.services.issue_ai_service import compare_resolution, verify_resolution
    from app.integrations.storage.storage_client import read_stored_image

    if settings.AI_RESOLUTION_CHECK_ENABLED and before_photo_urls:
        before_bytes = await asyncio.to_thread(read_stored_image, before_photo_urls[0])
        if before_bytes is not None:
            comparison = await compare_resolution(
                before_bytes, after_bytes, after_mime_type, user_id=worker_id
            )
            if comparison is not None:
                return comparison
    return await verify_resolution(after_bytes, after_mime_type, user_id=worker_id)


async def resolve_task(
    session: AsyncSession,
    worker: User,
    issue_id: uuid.UUID,
    after_photo: UploadedPhoto,
    resolution_notes: Optional[str],
) -> IssueResponse:
    """Resolve an in-progress task with an after-photo, which AI checks.

    With ``AI_RESOLUTION_CHECK_ENABLED`` the after-photo is compared with the first
    before-photo; otherwise, or when that cannot be done, the after-photo is checked alone.
    A poor result goes to admin review and never undoes the resolution. The upload and the
    AI check run with no transaction open; the issue is then locked and checked again,
    because a reassignment may have happened meanwhile.
    """
    from app.integrations.storage.storage_client import upload_image_or_raise

    issue = await IssueRepository(session).find_live(issue_id)
    if issue is None or issue.assigned_worker_id != worker.id:
        raise ResourceNotFoundError("Task", issue_id)
    if issue.status != IssueStatus.IN_PROGRESS:
        raise InvalidRequestError("Task must be in progress to resolve")
    if len(issue.after_photos or []) >= settings.MAX_PHOTOS_PER_ISSUE:
        raise ValidationError(
            "after_photo", f"At most {settings.MAX_PHOTOS_PER_ISSUE} after photos per issue"
        )
    await session.commit()

    validate_photo_file(
        after_photo.filename or "unknown", len(after_photo.content), after_photo.content_type
    )
    # Storage is a blocking client (Cloudinary or the local disk).
    url = await asyncio.to_thread(
        upload_image_or_raise,
        after_photo.content,
        f"after_{uuid.uuid4().hex[:SHORT_ID_LENGTH]}",
        user_id=str(worker.id),
        issue_id=str(issue_id),
    )
    verification = await _check_resolution(
        issue.before_photos or [],
        after_photo.content,
        after_photo.content_type.split(";")[0].strip() or "image/jpeg",
        worker.id,
    )

    locked = await lock_live_issue(session, issue_id)
    if locked is None or locked.assigned_worker_id != worker.id:
        raise ConflictError("This task was reassigned while you were uploading")
    if locked.status != IssueStatus.IN_PROGRESS:
        raise ConflictError(f"This task moved to '{locked.status}' while you were uploading")
    locked.after_photos = [*(locked.after_photos or []), url]
    locked.ai_is_resolved = verification.get("is_resolved")
    locked.ai_resolution_quality = verification.get("resolution_quality")
    locked.ai_resolution_notes = verification.get("notes")
    set_issue_status(locked, IssueStatus.RESOLVED)
    if resolution_notes:
        locked.resolution_notes = resolution_notes
    ward_id = locked.ward_id
    await session.commit()
    logger.info(
        "Worker %s resolved task %s (AI quality: %s)",
        worker.id,
        issue_id,
        verification.get("resolution_quality"),
    )

    await announce_resolution(session, issue_id)
    is_poor = (
        verification.get("resolution_quality") == POOR_RESOLUTION_QUALITY
        and verification.get("is_resolved") is False
    )
    if is_poor:
        await alert_admins_over_issue(
            session, "poor resolution", issue_id, ward_id, "poor_resolution"
        )
    return await respond_with_issue(session, issue_id, worker)

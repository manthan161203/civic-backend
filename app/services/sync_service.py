"""Offline sync: replay actions the app queued without a connection, through the online services.

- Each action calls the service its online route calls (``report_issue``, ``accept_task``,
  ``update_location``, ``add_comment``), so the rules are the same: the daily report limit,
  duplicate detection, auto-assignment and alerts for a report; a live task of one's own
  for a worker. Sync used to write the rows itself, so a worker could accept a deleted
  task and any signed-in user could set a location.
- An action is claimed in ``synced_actions`` inside the transaction that applies it, so a
  replayed batch, or two batches at once, apply it once. A replay returns the id the
  first call created.
- An action's time must be within the last 7 days (a little in the future is clock skew and
  taken as now). Any time was accepted, so a report could be backdated years to escalate at
  once. A location fix older than the stored one is ignored.
- One action failing does not stop the rest; its reason comes back, never raw SQL.
"""

import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Optional

from pydantic import ValidationError as PydanticValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import UserRole
from app.core.exceptions import (
    CivicException,
    ForbiddenError,
    InvalidRequestError,
    ResourceNotFoundError,
)
from app.core.logger import get_logger
from app.core.time import now_utc
from app.models.user_model import User
from app.repositories.issue_repository import IssueRepository
from app.repositories.sync_repository import SyncRepository
from app.schemas.issue_schemas import IssueCommentCreate, IssueCreate
from app.schemas.sync_schemas import SyncAction, SyncRequest, SyncResponse, SyncResult
from app.schemas.worker_schemas import WorkerLocationRequest
from app.services import comment_service, issue_command_service, worker_service
from app.services.worker_task_service import accept_task

logger = get_logger(__name__)

MAX_ACTION_AGE = timedelta(days=7)
ALLOWED_CLOCK_SKEW = timedelta(minutes=5)
REPORTER_ROLES = (UserRole.CITIZEN, UserRole.ADMIN)
NOTE_KEYS = ("notes", "note")
APPLY_FAILED = "Action could not be applied"

ActionHandler = Callable[[AsyncSession, User, SyncAction, datetime], Awaitable[Optional[uuid.UUID]]]


def _when(action: SyncAction) -> datetime:
    now = now_utc()
    if action.timestamp > now + ALLOWED_CLOCK_SKEW:
        raise InvalidRequestError("timestamp is in the future")
    if action.timestamp < now - MAX_ACTION_AGE:
        raise InvalidRequestError("timestamp is more than 7 days old")
    return min(action.timestamp, now)


def _first_error(error: PydanticValidationError) -> str:
    first = error.errors()[0]
    field = ".".join(str(part) for part in first.get("loc", ())) or "payload"
    return f"{field}: {first.get('msg', 'invalid')}"


def _require_worker(user: User) -> None:
    if user.role != UserRole.WORKER:
        raise ForbiddenError("Only workers can sync task and location actions")


def _require_issue_id(action: SyncAction) -> uuid.UUID:
    if action.issue_id is None:
        raise InvalidRequestError("issue_id required")
    return action.issue_id


async def _create_issue(
    session: AsyncSession, user: User, action: SyncAction, when: datetime
) -> Optional[uuid.UUID]:
    if user.role not in REPORTER_ROLES:
        raise ForbiddenError("Only citizens can file issues")
    try:
        request = IssueCreate(**action.payload)
    except PydanticValidationError as error:
        raise InvalidRequestError(_first_error(error)) from error
    issue = await issue_command_service.report_issue(session, user, request, reported_at=when)
    return issue.id


async def _accept_task(
    session: AsyncSession, user: User, action: SyncAction, when: datetime
) -> Optional[uuid.UUID]:
    """``start_task`` too: online, accepting a task is what starts it."""
    _require_worker(user)
    await accept_task(session, user, _require_issue_id(action))
    return None


async def _update_location(
    session: AsyncSession, user: User, action: SyncAction, when: datetime
) -> Optional[uuid.UUID]:
    _require_worker(user)
    try:
        request = WorkerLocationRequest(**action.payload)
    except PydanticValidationError as error:
        raise InvalidRequestError(_first_error(error)) from error
    await worker_service.update_location(session, user, request, recorded_at=when)
    return None


async def _add_note(
    session: AsyncSession, user: User, action: SyncAction, when: datetime
) -> Optional[uuid.UUID]:
    """An internal comment on one's own task, as the online note is."""
    _require_worker(user)
    issue_id = _require_issue_id(action)
    notes = next((action.payload[key] for key in NOTE_KEYS if action.payload.get(key)), None)
    if not notes or not str(notes).strip():
        raise InvalidRequestError("notes required in payload")
    issue = await IssueRepository(session).find_live(issue_id)
    if issue is None or issue.assigned_worker_id != user.id:
        raise ResourceNotFoundError("Task", issue_id)
    try:
        request = IssueCommentCreate(body=str(notes), parent_id=None, is_internal=True)
    except PydanticValidationError as error:
        raise InvalidRequestError(_first_error(error)) from error
    await comment_service.add_comment(session, issue_id, user, request, written_at=when)
    return None


HANDLERS: dict[str, ActionHandler] = {
    "create_issue": _create_issue,
    "accept_task": _accept_task,
    "start_task": _accept_task,
    "update_location": _update_location,
    "add_note": _add_note,
}


async def _apply(
    session: AsyncSession, user: User, action: SyncAction
) -> tuple[bool, Optional[uuid.UUID]]:
    """(newly applied, created id). Not newly applied: a parallel batch claimed it first."""
    handler = HANDLERS.get(action.action)
    if handler is None:
        raise InvalidRequestError(f"Unknown action: {action.action}")
    when = _when(action)
    repository = SyncRepository(session)
    if not await repository.claim(user.id, action.client_id, action.action):
        await session.rollback()
        return False, None
    # The handler's service commits the claim together with the action.
    created_id = await handler(session, user, action, when)
    if created_id is not None:
        await repository.set_resource(user.id, action.client_id, created_id)
        await session.commit()
    return True, created_id


async def sync_actions(session: AsyncSession, user: User, request: SyncRequest) -> SyncResponse:
    user_id = user.id
    repository = SyncRepository(session)
    applied_before = await repository.find_applied(
        user_id, [action.client_id for action in request.actions]
    )
    applied_now: dict[str, Optional[uuid.UUID]] = {}
    results: list[SyncResult] = []
    for action in request.actions:
        result = SyncResult(client_id=action.client_id, success=False)
        known = applied_before | applied_now
        if action.client_id in known:
            result.success = result.duplicate = True
            result.resource_id = known[action.client_id]
            results.append(result)
            continue
        try:
            is_new, created_id = await _apply(session, user, action)
        except CivicException as error:
            await session.rollback()
            result.error = error.message
        except SQLAlchemyError as error:
            await session.rollback()
            logger.warning(
                "Sync action %s failed for user %s: %s",
                action.action,
                user_id,
                error,
                exc_info=True,
            )
            result.error = APPLY_FAILED
        else:
            result.success = True
            if is_new:
                result.resource_id = created_id
                applied_now[action.client_id] = created_id
            else:
                result.duplicate = True
                result.resource_id = (
                    await repository.find_applied(user_id, [action.client_id])
                ).get(action.client_id)
        # A rollback expired the user; the next action reads it again.
        await session.refresh(user)
        results.append(result)
    processed = sum(1 for result in results if result.success and not result.duplicate)
    logger.info("Sync: %d of %d action(s) applied for user %s", processed, len(results), user_id)
    return SyncResponse(processed=processed, results=results)

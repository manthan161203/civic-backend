"""Disputes: the reporter of a resolved issue says it is not fixed, and an admin decides.

- Only the reporter disputes, and only a resolved issue; it goes back to open under the
  issue's row lock, keeping its worker so a rejected dispute can restore the resolution.
  One dispute per issue may be active (a unique partial index; a second one is a 409).
- The admins over the issue's ward, taluka and district, and the super admins, are told;
  every admin in the state used to be.
- An admin inside the issue's scope moves the dispute to ``under_review``, then accepts or
  rejects it. Accepting frees the issue for a new worker and clears the citizen's rating of
  the work that was undone. Rejecting puts the issue back to resolved, with a resolution
  time, if nothing has happened to it since.
- The decision reaches the citizen with the admin's note, in the notification and on the
  issue (``IssueResponse.latest_dispute``).
"""

import asyncio
import uuid

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import (
    ACTIVE_DISPUTE_STATUSES,
    DECIDED_DISPUTE_STATUSES,
    DisputeStatus,
    IssueStatus,
    UserRole,
)
from app.core.config import settings
from app.core.exceptions import (
    AuthorizationError,
    ConflictError,
    InvalidRequestError,
    ResourceNotFoundError,
    ValidationError,
)
from app.core.pagination import PageParams, build_page
from app.core.logger import get_logger
from app.models.dispute_model import Dispute
from app.models.user_model import User
from app.repositories.dispute_repository import DisputeRepository
from app.repositories.user_repository import UserRepository
from app.schemas.api_response_schemas import PageResponse
from app.schemas.dispute_schemas import DisputeCreateRequest, DisputeResponse, DisputeReviewRequest
from app.services.issue_command_service import (
    UploadedPhoto,
    lock_live_issue,
    notify_about_issue,
    clear_resolution_feedback,
    reassign_reopened_issue,
    set_issue_status,
    take_back_resolution,
)
from app.services.issue_query_service import get_readable_issue
from app.utils.photo_validation import validate_photo_file

logger = get_logger(__name__)

SHORT_ID_LENGTH = 8


async def create_dispute(
    session: AsyncSession, issue_id: uuid.UUID, user: User, request: DisputeCreateRequest
) -> DisputeResponse:
    issue = await lock_live_issue(session, issue_id)
    if issue is None:
        raise ResourceNotFoundError("Issue", issue_id)
    if issue.reporter_id != user.id:
        raise AuthorizationError("dispute", "an issue you did not report")
    if issue.status != IssueStatus.RESOLVED:
        raise InvalidRequestError("Only a resolved issue can be disputed")
    repository = DisputeRepository(session)
    if await repository.has_active(issue_id):
        raise ConflictError("This issue already has an open dispute")

    dispute = Dispute(issue_id=issue_id, citizen_id=user.id, reason=request.reason, photos=[])
    session.add(dispute)
    set_issue_status(issue, IssueStatus.OPEN)
    ward_id = issue.ward_id
    try:
        await session.flush()
    except IntegrityError as error:
        await session.rollback()
        raise ConflictError("This issue already has an open dispute") from error
    await session.refresh(dispute)
    response = DisputeResponse.model_validate(dispute)
    await session.commit()
    logger.info("Dispute %s filed on issue %s", response.id, issue_id)

    for admin in await UserRepository(session).list_active_admins_over_ward(ward_id):
        await notify_about_issue(
            session,
            "dispute opened",
            admin.id,
            "dispute_opened",
            issue_id,
            notification_type="system",
            action_type="open_dispute",
            issue_id_short=str(issue_id)[:SHORT_ID_LENGTH],
        )
    return response


async def add_photos(
    session: AsyncSession, issue_id: uuid.UUID, user: User, photos: list[UploadedPhoto]
) -> DisputeResponse:
    """Evidence photos for the caller's active dispute on the issue."""
    from app.integrations.storage.storage_client import upload_image_or_raise

    repository = DisputeRepository(session)
    dispute = await repository.find_active_by_citizen(issue_id, user.id)
    if dispute is None:
        raise ResourceNotFoundError("Active dispute", issue_id)
    if not photos:
        raise ValidationError("photos", "At least one photo is required")
    if len(dispute.photos or []) + len(photos) > settings.MAX_PHOTOS_PER_ISSUE:
        raise ValidationError(
            "photos", f"At most {settings.MAX_PHOTOS_PER_ISSUE} photos per dispute"
        )
    dispute_id = dispute.id
    # Uploads are slow; no transaction waits on them.
    await session.commit()

    urls = []
    for photo in photos:
        validate_photo_file(photo.filename or "unknown", len(photo.content), photo.content_type)
        urls.append(
            await asyncio.to_thread(
                upload_image_or_raise,
                photo.content,
                f"dispute_{uuid.uuid4().hex[:SHORT_ID_LENGTH]}",
                user_id=str(user.id),
                issue_id=str(issue_id),
            )
        )
    updated = await repository.append_photos(
        dispute_id, urls, max_photos=settings.MAX_PHOTOS_PER_ISSUE
    )
    if updated is None:
        await session.rollback()
        raise ConflictError(
            "The dispute was decided, or has its photos already. Nothing was added."
        )
    response = DisputeResponse.model_validate(updated)
    await session.commit()
    return response


async def list_for_issue(
    session: AsyncSession, issue_id: uuid.UUID, user: User
) -> list[DisputeResponse]:
    """The issue's disputes: its reporter, its assigned worker, or an admin inside its scope."""
    issue = await get_readable_issue(session, issue_id, user)
    if user.role == UserRole.CITIZEN and issue.reporter_id != user.id:
        raise ResourceNotFoundError("Issue", issue_id)
    disputes = await DisputeRepository(session).list_for_issue(issue_id)
    return [DisputeResponse.model_validate(dispute) for dispute in disputes]


async def list_in_scope(
    session: AsyncSession, admin: User, page: PageParams, *, status: DisputeStatus | None = None
) -> PageResponse[DisputeResponse]:
    repository = DisputeRepository(session)
    disputes, total = await repository.list_page(
        repository.select_in_scope(admin, status=status), offset=page.offset, limit=page.size
    )
    return build_page(
        [DisputeResponse.model_validate(dispute) for dispute in disputes], total, page
    )


async def review_dispute(
    session: AsyncSession, dispute_id: uuid.UUID, admin: User, request: DisputeReviewRequest
) -> DisputeResponse:
    dispute = await DisputeRepository(session).find_in_scope_for_update(dispute_id, admin)
    if dispute is None:
        raise ResourceNotFoundError("Dispute", dispute_id)
    if dispute.status not in ACTIVE_DISPUTE_STATUSES:
        raise ConflictError("This dispute is already decided")

    issue_id = dispute.issue_id
    citizen_id = dispute.citizen_id
    is_accepted = request.status == DisputeStatus.ACCEPTED
    resolving_worker_id = None
    if request.status in DECIDED_DISPUTE_STATUSES:
        issue = await lock_live_issue(session, issue_id)
        if issue is not None and issue.status == IssueStatus.OPEN:
            if is_accepted:
                resolving_worker_id = issue.assigned_worker_id
                issue.assigned_worker_id = None
                clear_resolution_feedback(issue)
            else:
                set_issue_status(issue, IssueStatus.RESOLVED)
        dispute.resolved_by = admin.id
    dispute.status = request.status
    if request.admin_notes is not None:
        dispute.admin_notes = request.admin_notes
    await session.flush()
    await session.refresh(dispute)
    response = DisputeResponse.model_validate(dispute)
    await session.commit()
    logger.info("Dispute %s moved to %s by admin %s", dispute_id, request.status, admin.id)

    if request.status in DECIDED_DISPUTE_STATUSES:
        # The admin's note to the citizen was saved and shown to nobody (B67).
        admin_note = (response.admin_notes or "").strip()
        note_fields = {"admin_note": admin_note} if admin_note else {}
        await notify_about_issue(
            session,
            "dispute decided",
            citizen_id,
            "dispute_resolved_with_note" if admin_note else "dispute_resolved",
            issue_id,
            notification_type="system",
            action_type="open_issue",
            issue_id_short=str(issue_id)[:SHORT_ID_LENGTH],
            outcome=request.status.value,
            **note_fields,
        )
    if is_accepted:
        # The resolution was not real: what it paid the worker and the reporter goes back.
        await take_back_resolution(session, issue_id, resolving_worker_id, citizen_id)
        await reassign_reopened_issue(session, issue_id)
    return response

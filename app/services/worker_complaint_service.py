"""Complaints about workers: a reporter files one, an admin over the worker decides it.

- A complaint names an issue the caller reported, and it is about that issue's worker.
  Before, anyone could file one against any worker in the state, with or without an issue.
- One open complaint per citizen per issue, checked under the issue's row lock.
- The admins over the issue's ward are told; every admin in the state used to be.
- Evidence photos upload off the event loop and are appended in one statement, at most
  ``MAX_PHOTOS_PER_ISSUE``; the old route uploaded on the event loop with no limit, and
  parallel uploads dropped each other's photos.
- The per-worker summary is limited to workers inside the admin's jurisdiction, and a
  complaint under investigation is no longer counted as dismissed.
- A decided complaint (resolved or dismissed) cannot be decided again.
"""

import asyncio
import uuid
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import (
    ACTIVE_COMPLAINT_STATUSES,
    ComplaintStatus,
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
from app.core.logger import get_logger
from app.core.pagination import PageParams, build_page
from app.models.user_model import User
from app.models.worker_complaint_model import WorkerComplaint
from app.repositories.user_repository import UserRepository
from app.repositories.worker_complaint_repository import WorkerComplaintRepository
from app.schemas.api_response_schemas import PageResponse
from app.schemas.worker_complaint_schemas import (
    WorkerComplaintCreateRequest,
    WorkerComplaintResponse,
    WorkerComplaintReviewRequest,
    WorkerComplaintSummaryResponse,
)
from app.services.issue_command_service import (
    UploadedPhoto,
    alert_admins_over_issue,
    lock_live_issue,
)
from app.services.utils import validate_photo_file

logger = get_logger(__name__)

SHORT_ID_LENGTH = 8


async def create_complaint(
    session: AsyncSession,
    citizen: User,
    request: WorkerComplaintCreateRequest,
    *,
    expected_worker_id: Optional[uuid.UUID] = None,
) -> WorkerComplaintResponse:
    """File a complaint about the worker on an issue the caller reported.

    ``expected_worker_id`` is the worker the legacy body names; it must be the issue's.
    """
    issue = await lock_live_issue(session, request.issue_id)
    if issue is None:
        raise ResourceNotFoundError("Issue", request.issue_id)
    if issue.reporter_id != citizen.id:
        raise AuthorizationError("complain about", "the worker on an issue you did not report")
    worker_id = issue.assigned_worker_id
    if worker_id is None:
        raise InvalidRequestError("No worker has been assigned to this issue")
    if expected_worker_id is not None and expected_worker_id != worker_id:
        raise ValidationError("worker_id", "is not the worker assigned to this issue")
    repository = WorkerComplaintRepository(session)
    if await repository.has_active_on_issue(citizen.id, issue.id):
        raise ConflictError("You already have an open complaint about this issue's worker")

    complaint = WorkerComplaint(
        worker_id=worker_id,
        citizen_id=citizen.id,
        issue_id=issue.id,
        reason=request.reason,
        description=request.description,
        photos=[],
        status=ComplaintStatus.PENDING,
    )
    session.add(complaint)
    ward_id = issue.ward_id
    await session.flush()
    await session.refresh(complaint)
    response = WorkerComplaintResponse.model_validate(complaint)
    await session.commit()
    logger.info("Complaint %s filed about worker %s", response.id, worker_id)

    await alert_admins_over_issue(
        session,
        "worker complaint",
        request.issue_id,
        ward_id,
        "worker_complaint",
        action_type="open_complaint",
    )
    return response


async def add_photos(
    session: AsyncSession, complaint_id: uuid.UUID, citizen: User, photos: list[UploadedPhoto]
) -> WorkerComplaintResponse:
    from app.services.storage import upload_image_or_raise

    repository = WorkerComplaintRepository(session)
    complaint = await repository.find_filed_by(complaint_id, citizen.id)
    if complaint is None:
        raise ResourceNotFoundError("Complaint", complaint_id)
    if not photos:
        raise ValidationError("photos", "At least one photo is required")
    if complaint.status not in ACTIVE_COMPLAINT_STATUSES:
        raise ConflictError("This complaint is already decided")
    if len(complaint.photos or []) + len(photos) > settings.MAX_PHOTOS_PER_ISSUE:
        raise ValidationError(
            "photos", f"At most {settings.MAX_PHOTOS_PER_ISSUE} photos per complaint"
        )
    # Uploads are slow; no transaction waits on them.
    await session.commit()

    urls = []
    for photo in photos:
        validate_photo_file(photo.filename or "unknown", len(photo.content), photo.content_type)
        urls.append(
            await asyncio.to_thread(
                upload_image_or_raise,
                photo.content,
                f"complaint_{uuid.uuid4().hex[:SHORT_ID_LENGTH]}",
                user_id=str(citizen.id),
            )
        )
    updated = await repository.append_photos(
        complaint_id, urls, max_photos=settings.MAX_PHOTOS_PER_ISSUE
    )
    if updated is None:
        await session.rollback()
        raise ConflictError(
            "The complaint was decided, or has its photos already. Nothing was added."
        )
    response = WorkerComplaintResponse.model_validate(updated)
    await session.commit()
    return response


async def list_filed(
    session: AsyncSession, citizen: User, page: PageParams
) -> PageResponse[WorkerComplaintResponse]:
    repository = WorkerComplaintRepository(session)
    complaints, total = await repository.list_page(
        repository.select_filed_by(citizen.id), offset=page.offset, limit=page.size
    )
    return build_page(
        [WorkerComplaintResponse.model_validate(complaint) for complaint in complaints],
        total,
        page,
    )


async def list_in_scope(
    session: AsyncSession,
    admin: User,
    page: PageParams,
    *,
    status: Optional[ComplaintStatus] = None,
    worker_id: Optional[uuid.UUID] = None,
) -> PageResponse[WorkerComplaintResponse]:
    """Complaints about workers inside the admin's jurisdiction, with each worker's name."""
    repository = WorkerComplaintRepository(session)
    complaints, total = await repository.list_page(
        repository.select_in_scope(admin, status=status, worker_id=worker_id),
        offset=page.offset,
        limit=page.size,
    )
    worker_names = await repository.find_worker_names(
        complaint.worker_id for complaint in complaints
    )
    items = [
        WorkerComplaintResponse.model_validate(complaint).model_copy(
            update={"worker_name": worker_names.get(complaint.worker_id)}
        )
        for complaint in complaints
    ]
    return build_page(items, total, page)


async def review_complaint(
    session: AsyncSession,
    complaint_id: uuid.UUID,
    admin: User,
    request: WorkerComplaintReviewRequest,
) -> WorkerComplaintResponse:
    repository = WorkerComplaintRepository(session)
    complaint = await repository.find_in_scope_for_update(complaint_id, admin)
    if complaint is None:
        raise ResourceNotFoundError("Complaint", complaint_id)
    if complaint.status not in ACTIVE_COMPLAINT_STATUSES:
        raise ConflictError("This complaint is already decided")
    complaint.status = request.status
    if request.admin_notes is not None:
        complaint.admin_notes = request.admin_notes
    if request.status != ComplaintStatus.INVESTIGATING:
        complaint.resolved_by = admin.id
    await session.flush()
    await session.refresh(complaint)
    response = WorkerComplaintResponse.model_validate(complaint)
    await session.commit()
    logger.info("Complaint %s moved to %s by admin %s", complaint_id, request.status, admin.id)
    return response


async def get_worker_summary(
    session: AsyncSession, worker_id: uuid.UUID, admin: User
) -> WorkerComplaintSummaryResponse:
    """Complaint counts for a worker inside the admin's jurisdiction; 404 for anyone else."""
    users = UserRepository(session)
    worker = await users.find_by_id(worker_id)
    if (
        worker is None
        or worker.role != UserRole.WORKER
        or not await users.is_inside_scope_of(worker_id, admin)
    ):
        raise ResourceNotFoundError("Worker", worker_id)
    counts = await WorkerComplaintRepository(session).count_by_status(worker_id)
    return WorkerComplaintSummaryResponse(
        worker_id=worker_id,
        total_complaints=sum(counts.values()),
        pending=counts.get(ComplaintStatus.PENDING, 0),
        investigating=counts.get(ComplaintStatus.INVESTIGATING, 0),
        resolved=counts.get(ComplaintStatus.RESOLVED, 0),
        dismissed=counts.get(ComplaintStatus.DISMISSED, 0),
    )

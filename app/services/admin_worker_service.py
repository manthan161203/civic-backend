"""Workers as an admin manages them, inside the admin's area: list, invite, edit,
deactivate, locate, report, and suggest one for an issue.

- Deactivating, by the deactivate route or by an edit that sets ``is_active`` false, ends
  every session and clears the push token (``end_all_sessions``). The edit used to switch
  the flag alone, and the worker stayed signed in.
- A duplicate phone or email is a 409 even when two requests race (``flush_or_conflict``);
  the check-then-write answered 500 for the second.
- Completed work means finished live tasks, as on every board; the profile counted
  "resolved" only and counted deleted issues.
- An unnamed worker is "Assigned worker" on the map, never their phone number.
- Suggestions rank in code by availability, shift, distance and workload, with the reasons.
"""

import asyncio
import secrets
import uuid
from datetime import timedelta
from typing import Optional

from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import UserRole
from app.constants.issues import FINISHED_ISSUE_STATUSES, UNNAMED_WORKER_LABEL
from app.core.config import settings
from app.core.database import end_read_transaction, flush_or_conflict
from app.core.exceptions import (
    AuthorizationError,
    ConflictError,
    InvalidRequestError,
    ResourceNotFoundError,
)
from app.core.logger import get_logger
from app.core.pagination import PageParams, build_page
from app.core.security import hash_password
from app.core.time import local_tz, now_local, now_utc
from app.models.issue_model import Issue
from app.models.user_model import User
from app.repositories.admin_worker_repository import AdminWorkerRepository, WorkerFilters
from app.repositories.issue_repository import IssueRepository
from app.repositories.location_repository import WardRepository
from app.repositories.user_repository import UserRepository
from app.schemas.admin_worker_schemas import (
    AdminWorkerLocationResponse,
    DailyResolvedCount,
    WorkerCreateRequest,
    WorkerInvitationResponse,
    WorkerProfileResponse,
    WorkerReportResponse,
    WorkerSuggestion,
    WorkerSuggestionsResponse,
    WorkerTaskStats,
    WorkerUpdateRequest,
)
from app.schemas.api_response_schemas import PageResponse
from app.schemas.auth_schemas import UserResponse
from app.services.geo_service import composite_score, rejected_worker_ids
from app.services.token_service import end_all_sessions
from app.utils.geo_math import haversine_km
from app.utils.shift_schedule import is_on_shift

logger = get_logger(__name__)

TEMP_PASSWORD_BYTES = 12
DUPLICATE_ACCOUNT_MESSAGE = "Phone number or email address already registered"
MAX_SUGGESTIONS = 5


async def _get_worker(
    session: AsyncSession, worker_id: uuid.UUID, admin: User, *, for_update: bool = False
) -> User:
    worker = await AdminWorkerRepository(session).find_in_scope(
        worker_id, admin, for_update=for_update
    )
    if worker is None:
        raise ResourceNotFoundError("Worker", worker_id)
    return worker


async def _place_for_ward(
    session: AsyncSession, admin: User, ward_id: uuid.UUID
) -> tuple[str, uuid.UUID, uuid.UUID]:
    """The ward's name, taluka and district; 404 for an unknown ward, 403 outside the area.

    The name is copied into the worker's ``ward`` text, so a worker placed by ward id
    shows its ward instead of a blank.
    """
    wards = WardRepository(session)
    place = await wards.find_place_ids(ward_id)
    ward = await wards.find_by_id(ward_id)
    if place is None or ward is None:
        raise ResourceNotFoundError("Ward", ward_id)
    if not await wards.is_in_admin_scope(ward_id, admin):
        raise AuthorizationError("place a worker in", "a ward outside your area")
    taluka_id, district_id = place
    return ward.name, taluka_id, district_id


# ── Reads ─────────────────────────────────────────────────────────────────────


async def list_workers(
    session: AsyncSession, admin: User, filters: WorkerFilters, page: PageParams
) -> PageResponse[UserResponse]:
    repository = AdminWorkerRepository(session)
    workers, total = await repository.list_page(
        repository.select_workers(admin, filters), offset=page.offset, limit=page.size
    )
    return build_page([UserResponse.model_validate(worker) for worker in workers], total, page)


async def get_worker_profile(
    session: AsyncSession, admin: User, worker_id: uuid.UUID
) -> WorkerProfileResponse:
    worker = await _get_worker(session, worker_id, admin)
    finished, pending, average = await AdminWorkerRepository(session).count_task_stats(worker_id)
    return WorkerProfileResponse(
        **UserResponse.model_validate(worker).model_dump(),
        stats=WorkerTaskStats(
            tasks_resolved=finished,
            tasks_pending=pending,
            avg_rating=round(average, 2) if average is not None else None,
        ),
    )


def _to_location(worker: User) -> AdminWorkerLocationResponse:
    return AdminWorkerLocationResponse(
        worker_id=worker.id,
        name=worker.name or UNNAMED_WORKER_LABEL,
        ward=worker.ward,
        department=worker.department,
        is_online=worker.is_online,
        is_available=worker.is_available,
        latitude=worker.latitude,
        longitude=worker.longitude,
        location_updated_at=worker.location_updated_at,
    )


async def list_locations(
    session: AsyncSession, admin: User, *, online_only: bool
) -> list[AdminWorkerLocationResponse]:
    workers = await AdminWorkerRepository(session).list_located(admin, online_only=online_only)
    return [_to_location(worker) for worker in workers]


async def get_location(
    session: AsyncSession, admin: User, worker_id: uuid.UUID
) -> AdminWorkerLocationResponse:
    return _to_location(await _get_worker(session, worker_id, admin))


async def get_report(
    session: AsyncSession, admin: User, worker_id: uuid.UUID, days: int
) -> WorkerReportResponse:
    worker = await _get_worker(session, worker_id, admin)
    repository = AdminWorkerRepository(session)
    since = now_utc() - timedelta(days=days)
    counts = await repository.count_report(worker_id, since)
    local_day = func.date(func.timezone(str(local_tz()), Issue.resolved_at))
    daily = await repository.count_finished_by(worker_id, since, local_day, by_resolution=True)
    by_type = await repository.count_finished_by(
        worker_id, since, Issue.issue_type, by_resolution=False
    )
    total = counts["total_assigned"]
    return WorkerReportResponse(
        worker_id=worker.id,
        name=worker.name or UNNAMED_WORKER_LABEL,
        ward=worker.ward,
        department=worker.department,
        period_days=days,
        resolution_rate=round(counts["resolved"] / total * 100, 1) if total else 0.0,
        by_issue_type=by_type,
        daily_resolved=[
            DailyResolvedCount(date=day, resolved=count) for day, count in daily.items()
        ],
        **counts,
    )


# ── Invitations ───────────────────────────────────────────────────────────────


async def _send_invitation(worker: User, temp_password: str) -> bool:
    """Delivery may fail; the password is committed and returned to the admin then."""
    from app.services.email_service import send_worker_invitation

    if not worker.email:
        return False
    try:
        return await send_worker_invitation(
            to_email=worker.email,
            worker_name=worker.name or "",
            phone=worker.phone or "",
            temp_password=temp_password,
        )
    except Exception:
        logger.exception("Invitation email failed for worker %s", worker.id)
        return False


def _invitation_response(
    worker: User, temp_password: str, email_sent: bool
) -> WorkerInvitationResponse:
    is_delivered = email_sent and settings.EMAIL_BACKEND != "console"
    if is_delivered:
        message = f"Invitation email sent to {worker.email}."
    elif settings.EMAIL_BACKEND == "console":
        message = (
            "EMAIL_BACKEND is 'console', so no email was sent. "
            "Give the temporary password below to the worker."
        )
    else:
        message = (
            "The invitation email could not be delivered. Give the temporary password below "
            "to the worker, or resend the invitation once email is working again."
        )
    return WorkerInvitationResponse(
        user=UserResponse.model_validate(worker),
        invitation_email_sent=is_delivered,
        temp_password=None if is_delivered else temp_password,
        message=message,
    )


async def create_worker(
    session: AsyncSession, admin: User, request: WorkerCreateRequest
) -> WorkerInvitationResponse:
    """A new worker inside the admin's area, invited by email with a temporary password."""
    users = UserRepository(session)
    if await users.is_phone_taken(request.phone) or await users.is_email_taken(request.email):
        raise ConflictError(DUPLICATE_ACCOUNT_MESSAGE)
    ward_id = admin.ward_id if admin.role == UserRole.WARD_ADMIN else request.ward_id
    ward_name = request.ward
    taluka_id: Optional[uuid.UUID]
    district_id: Optional[uuid.UUID]
    if ward_id is not None:
        ward_name, taluka_id, district_id = await _place_for_ward(session, admin, ward_id)
    elif admin.role == UserRole.ADMIN:
        taluka_id, district_id = request.taluka_id, request.district_id
    else:
        # A scoped admin who names no ward places the worker in their own taluka or district.
        taluka_id, district_id = admin.taluka_id, admin.district_id

    temp_password = secrets.token_urlsafe(TEMP_PASSWORD_BYTES)
    worker = User(
        phone=request.phone,
        email=request.email,
        # The inviting admin vouches for the address (the user's decision, 2026-12-07).
        email_verified_at=now_utc(),
        name=request.name,
        ward=ward_name,
        ward_id=ward_id,
        taluka_id=taluka_id,
        district_id=district_id,
        department=request.department,
        role=UserRole.WORKER,
        # bcrypt is slow on purpose; it must not run on the event loop.
        password_hash=await asyncio.to_thread(hash_password, temp_password),
        is_active=False,
        must_change_password=True,
        invitation_sent_at=now_utc(),
    )
    session.add(worker)
    await flush_or_conflict(session, DUPLICATE_ACCOUNT_MESSAGE)
    await session.refresh(worker)
    await session.commit()
    logger.info("Admin %s created worker %s", admin.id, worker.id)
    return _invitation_response(
        worker, temp_password, await _send_invitation(worker, temp_password)
    )


async def resend_invitation(
    session: AsyncSession, admin: User, worker_id: uuid.UUID
) -> WorkerInvitationResponse:
    """A fresh temporary password, re-sent; the old one stops working."""
    worker = await _get_worker(session, worker_id, admin, for_update=True)
    if not worker.must_change_password:
        raise ConflictError(
            "This worker has already set their own password; use password reset instead."
        )
    if not worker.email:
        raise ConflictError("This worker has no email address on file.")
    temp_password = secrets.token_urlsafe(TEMP_PASSWORD_BYTES)
    worker.password_hash = await asyncio.to_thread(hash_password, temp_password)
    worker.invitation_sent_at = now_utc()
    await session.commit()
    logger.info("Admin %s resent the invitation for worker %s", admin.id, worker_id)
    return _invitation_response(
        worker, temp_password, await _send_invitation(worker, temp_password)
    )


# ── Changes ───────────────────────────────────────────────────────────────────


async def update_worker(
    session: AsyncSession, admin: User, worker_id: uuid.UUID, request: WorkerUpdateRequest
) -> UserResponse:
    worker = await _get_worker(session, worker_id, admin, for_update=True)
    if request.name is not None:
        worker.name = request.name
    if request.ward is not None:
        worker.ward = request.ward
    if request.department is not None:
        worker.department = request.department
    if request.ward_id is not None:
        worker.ward, worker.taluka_id, worker.district_id = await _place_for_ward(
            session, admin, request.ward_id
        )
        worker.ward_id = request.ward_id
    if request.phone is not None and request.phone != worker.phone:
        if await UserRepository(session).is_phone_taken(request.phone, except_user_id=worker_id):
            raise ConflictError("Phone number already in use")
        worker.phone = request.phone
    await flush_or_conflict(session, "Phone number already in use")
    if request.is_active is False and worker.is_active:
        await _deactivate(session, worker)
    elif request.is_active is True:
        worker.is_active = True
    await session.commit()
    logger.info("Admin %s updated worker %s", admin.id, worker_id)
    return UserResponse.model_validate(worker)


async def _deactivate(session: AsyncSession, worker: User) -> None:
    worker.is_active = False
    worker.is_online = False
    worker.is_available = False
    # A pending invitation would let the worker sign in and undo this.
    worker.must_change_password = False
    worker.invitation_sent_at = None
    await end_all_sessions(session, worker.id)


async def deactivate_worker(
    session: AsyncSession, admin: User, worker_id: uuid.UUID
) -> UserResponse:
    worker = await _get_worker(session, worker_id, admin, for_update=True)
    await _deactivate(session, worker)
    await session.commit()
    logger.info("Admin %s deactivated worker %s", admin.id, worker_id)
    return UserResponse.model_validate(worker)


async def reactivate_worker(
    session: AsyncSession, admin: User, worker_id: uuid.UUID
) -> UserResponse:
    worker = await _get_worker(session, worker_id, admin, for_update=True)
    worker.is_active = True
    await session.commit()
    logger.info("Admin %s reactivated worker %s", admin.id, worker_id)
    return UserResponse.model_validate(worker)


# ── Suggestions ───────────────────────────────────────────────────────────────


async def suggest_workers(
    session: AsyncSession, admin: User, issue_id: uuid.UUID, *, explain: bool = False
) -> WorkerSuggestionsResponse:
    """Workers who could take the issue, best first, and why.

    With ``explain`` (and ``AI_WORKER_SUGGESTION_EXPLANATION_ENABLED``) a model writes the
    ranking up in a few sentences; it only explains, the order is decided here.

    Online and available workers come first, then those on shift, then by the same score
    auto-assignment uses: distance in km plus a penalty per open task. Workers outside the
    admin's area, outside the issue's district, or who turned the issue down are left out.
    """
    issues = IssueRepository(session)
    issue = await issues.find_live(issue_id)
    if issue is None or not await issues.is_within_admin_scope(issue_id, admin):
        raise ResourceNotFoundError("Issue", issue_id)
    if issue.status in FINISHED_ISSUE_STATUSES:
        raise InvalidRequestError("A resolved or closed issue needs no worker")
    place = await WardRepository(session).find_place_ids(issue.ward_id) if issue.ward_id else None
    repository = AdminWorkerRepository(session)
    candidates = await repository.list_candidates(
        admin, district_id=place[1] if place else None, excluded_ids=rejected_worker_ids(issue)
    )
    candidate_ids = [worker.id for worker in candidates]
    open_tasks = await repository.count_open_tasks(candidate_ids)
    shifts = await repository.list_shifts(candidate_ids)
    now = now_local()

    suggestions = []
    for worker in candidates:
        tasks = open_tasks.get(worker.id, 0)
        distance = (
            round(
                haversine_km(issue.latitude, issue.longitude, worker.latitude, worker.longitude), 2
            )
            if worker.latitude is not None and worker.longitude is not None
            else None
        )
        schedule = shifts.get(worker.id)
        on_shift = schedule is None or is_on_shift(schedule, now)
        reasons = [
            f"{distance} km away" if distance is not None else "no recent GPS position",
            f"{tasks} open task{'s' if tasks != 1 else ''}",
            "online" if worker.is_online else "offline",
            "on shift now" if on_shift else "off shift now",
        ]
        if not worker.is_available:
            reasons.append("paused new tasks")
        if issue.department and worker.department == issue.department:
            reasons.append(f"works in {issue.department}")
        suggestions.append(
            WorkerSuggestion(
                worker_id=worker.id,
                name=worker.name or UNNAMED_WORKER_LABEL,
                distance_km=distance,
                open_tasks=tasks,
                is_online=worker.is_online,
                is_available=worker.is_available,
                is_on_shift=on_shift,
                score=round(composite_score(distance if distance is not None else 0.0, tasks), 2),
                reasons=reasons,
            )
        )
    suggestions.sort(
        key=lambda suggestion: (
            not (suggestion.is_online and suggestion.is_available),
            not suggestion.is_on_shift,
            suggestion.distance_km is None,
            suggestion.score,
        )
    )
    ranked = suggestions[:MAX_SUGGESTIONS]
    explanation = None
    if explain and ranked and settings.AI_WORKER_SUGGESTION_EXPLANATION_ENABLED:
        from app.services.insight_ai_service import explain_worker_suggestions

        # The model may take longer than Postgres lets a transaction sit idle.
        await end_read_transaction(session)
        explanation = await explain_worker_suggestions(
            {"type": issue.issue_type, "priority": issue.priority, "department": issue.department},
            [
                {
                    "rank": f"#{position}",
                    "distance_km": suggestion.distance_km,
                    "open_tasks": suggestion.open_tasks,
                    "is_online": suggestion.is_online,
                    "is_available": suggestion.is_available,
                    "is_on_shift": suggestion.is_on_shift,
                }
                for position, suggestion in enumerate(ranked, start=1)
            ],
            user_id=admin.id,
        )
    return WorkerSuggestionsResponse(issue_id=issue_id, suggestions=ranked, explanation=explanation)

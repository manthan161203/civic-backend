"""Changing issues: report one, add and remove photos, update it, reopen it.

Owns the issue's own writes on the async session. Work that belongs to domains
that have not moved yet (auto-assignment, notifications, SMS, rewards) runs
through ``session.run_sync`` against the same transaction's connection.
"""

import asyncio
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import func, inspect, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.constants.enums import ADMIN_ROLES, IssuePriority, IssueStatus, UserRole
from app.constants.geo import NEAREST_WARD_RADIUS_KM
from app.constants.issues import (
    DAILY_ISSUE_LIMIT_CITIZEN,
    DAILY_REPORT_LOCK_NAMESPACE,
    FINISHED_ISSUE_STATUSES,
    ISSUE_PRIORITY_DEFAULT,
    ISSUE_SEVERITY_DEFAULT,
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
from app.core.database import is_lock_timeout
from app.core.time import local_tz, now_utc
from app.models.issue_model import Issue
from app.models.location_model import Ward
from app.models.user_model import User
from app.repositories.custom_issue_type_repository import CustomIssueTypeRepository
from app.repositories.issue_repository import IssueRepository
from app.repositories.user_repository import UserRepository
from app.schemas.issue_schemas import IssueCreate, IssueResponse, IssueUpdate
from app.services.custom_issue_type_service import build_custom_type_slug
from app.services.issue_query_service import to_issue_responses
from app.services.location_service import find_nearest_ward
from app.services.manual_assignment_service import ensure_assignable
from app.utils.photo_validation import validate_photo_file
from app.utils.geo_math import bounding_box, haversine_km
from app.utils.issue_type_label import build_issue_type_label, with_indefinite_article
from app.utils.signed_uploads import is_same_photo

logger = get_logger(__name__)

SOS_RADIUS_KM = 0.5
NEARBY_DUPLICATE_WINDOW = timedelta(hours=48)
SAME_WARD_DUPLICATE_WINDOW = timedelta(hours=24)
FAST_RESOLUTION_WINDOW = timedelta(hours=24)
SUBSCRIBER_PUSH_BODY_LENGTH = 120
SHORT_ID_LENGTH = 8
REOPENED_NOTE_PREFIX = "[REOPENED] "
OUTSIDE_COVERED_AREA_MESSAGE = (
    "This place is outside the areas Civic Seva covers. Move the pin to your ward."
)


class PhotoKind:
    BEFORE = "before"
    AFTER = "after"


@dataclass(frozen=True)
class UploadedPhoto:
    filename: str
    content_type: str
    content: bytes


# Who may move an issue from one status to the next. Every admin role has the
# same authority here; which issues each may touch is the scope check's job.
STATUS_TRANSITIONS: dict[tuple[str, str], frozenset[str]] = {
    (IssueStatus.OPEN, IssueStatus.ASSIGNED): frozenset({"admin"}),
    (IssueStatus.OPEN, IssueStatus.IN_PROGRESS): frozenset({"admin"}),
    (IssueStatus.ASSIGNED, IssueStatus.IN_PROGRESS): frozenset({"worker", "admin"}),
    (IssueStatus.IN_PROGRESS, IssueStatus.RESOLVED): frozenset({"worker", "admin"}),
    (IssueStatus.RESOLVED, IssueStatus.CLOSED): frozenset({"citizen", "admin"}),
    (IssueStatus.RESOLVED, IssueStatus.OPEN): frozenset({"admin"}),
    (IssueStatus.CLOSED, IssueStatus.OPEN): frozenset({"admin"}),
    (IssueStatus.OPEN, IssueStatus.OPEN): frozenset({"citizen", "worker", "admin"}),
}

# Resolving one of these as a worker needs an after-photo first.
PRIORITIES_NEEDING_AFTER_PHOTO = (IssuePriority.URGENT, IssuePriority.HIGH)


def validate_status_transition(current_status: str, new_status: str, role: str) -> None:
    """422 unless ``role`` may move an issue from ``current_status`` to ``new_status``."""
    role_group = "admin" if role in ADMIN_ROLES else role
    transition = (current_status, new_status)
    allowed_roles = STATUS_TRANSITIONS.get(transition)
    if allowed_roles is None:
        next_states = ", ".join(dst for (src, dst) in STATUS_TRANSITIONS if src == current_status)
        raise ValidationError(
            "invalid_status_transition",
            f"Cannot transition from '{current_status}' to '{new_status}' for role '{role_group}'. "
            f"Valid next states from '{current_status}': {next_states}",
        )
    if role_group not in allowed_roles:
        raise ValidationError(
            "unauthorized_status_transition",
            f"Role '{role_group}' cannot transition to '{new_status}'. "
            f"Allowed roles: {', '.join(sorted(allowed_roles))}",
        )


def set_issue_status(issue: Issue, new_status: str) -> None:
    """Change the status and keep ``resolved_at`` and ``started_at`` in step with it.

    PATCH never set ``resolved_at``, only the worker task route did, so issues
    resolved here had no resolution time: ward health had no speed for them and
    the timeline had no "resolved" step. ``started_at`` is the timeline's "Worker
    started working" step: stamped on the first move to in progress, and cleared
    when the issue opens again so the next start is stamped afresh.
    """
    issue.status = new_status
    if new_status == IssueStatus.RESOLVED and issue.resolved_at is None:
        issue.resolved_at = now_utc()
    elif new_status in (IssueStatus.OPEN, IssueStatus.ASSIGNED, IssueStatus.IN_PROGRESS):
        issue.resolved_at = None
    if new_status == IssueStatus.IN_PROGRESS and issue.started_at is None:
        issue.started_at = now_utc()
    elif new_status in (IssueStatus.OPEN, IssueStatus.ASSIGNED):
        issue.started_at = None


def clear_resolution_feedback(issue: Issue) -> None:
    """Forget the citizen's rating of a resolution that was undone.

    After a reopen the stars stayed on the issue (B68), rating work that no longer counted,
    and the citizen could not rate the next fix. The rating reward is keyed on the issue, so
    rating again does not pay twice.
    """
    issue.citizen_rating = None


async def respond_with_issue(
    session: AsyncSession, issue_id: uuid.UUID, user: User
) -> IssueResponse:
    """The issue as the API returns it, reloaded so relationships match what was just written."""
    repository = IssueRepository(session)
    issue = await repository.find_with_people(issue_id)
    if issue is None:
        raise ResourceNotFoundError("Issue", issue_id)
    [response] = await to_issue_responses(repository, [issue], user)
    return response


async def _run_side_effect(session: AsyncSession, description: str, work) -> None:
    """Run sync work from an unmoved domain; its failure is logged, never raised.

    That work commits on its own, and some of it swallows its own database errors. A
    swallowed error leaves the request's transaction aborted, so the response that
    follows failed with a 500 after the issue was already saved, and the client sent
    the report again. Afterwards the transaction is checked, rolled back if it is
    broken, and every object the request still holds is loaded again.
    """
    held_objects = list(session.identity_map.values())
    try:
        await session.run_sync(work)
    except Exception:
        logger.exception("Issue side effect failed: %s", description)
    try:
        await session.execute(select(1))
    except DBAPIError:
        logger.warning("Issue side effect left a broken transaction: %s", description)
        await session.rollback()
    for held_object in held_objects:
        state = inspect(held_object, raiseerr=False)
        if state is not None and state.persistent and state.expired_attributes:
            await session.refresh(held_object)


async def lock_live_issue(session: AsyncSession, issue_id: uuid.UUID) -> Optional[Issue]:
    """The live issue, locked for this transaction; 409 when another change holds it too long."""
    try:
        return await IssueRepository(session).find_live_for_update(issue_id)
    except DBAPIError as error:
        if not is_lock_timeout(error):
            raise
        await session.rollback()
        raise ConflictError("Someone else is changing this issue right now. Try again.") from error


# ── Report ────────────────────────────────────────────────────────────────────


async def _ensure_under_daily_limit(session: AsyncSession, reporter: User) -> None:
    """Refuse the report when the citizen already reached today's limit.

    The count and the insert used to be separate steps, so parallel reports all passed
    the count. A per-reporter advisory lock, held until the report is committed, makes
    them count one at a time. The day starts at local midnight, not at 00:00 UTC.
    """
    if reporter.role != UserRole.CITIZEN:
        return
    await session.execute(
        select(
            func.pg_advisory_xact_lock(DAILY_REPORT_LOCK_NAMESPACE, func.hashtext(str(reporter.id)))
        )
    )
    start_of_day = (
        now_utc().astimezone(local_tz()).replace(hour=0, minute=0, second=0, microsecond=0)
    )
    reported_today = await IssueRepository(session).count_reported_since(reporter.id, start_of_day)
    if reported_today >= DAILY_ISSUE_LIMIT_CITIZEN:
        raise ValidationError(
            "daily_limit",
            f"Daily limit reached. You can report at most {DAILY_ISSUE_LIMIT_CITIZEN} "
            "issues per day. Please try again tomorrow.",
        )


async def _remember_custom_type(session: AsyncSession, label: str, suggested_by: uuid.UUID) -> None:
    """Count a free-text "other" type, so admins can approve the common ones as real types."""
    slug = build_custom_type_slug(label)
    if slug:
        await CustomIssueTypeRepository(session).count_use(slug, label, suggested_by)


async def _resolve_report_ward(
    session: AsyncSession, request: IssueCreate
) -> tuple[uuid.UUID, str]:
    """The ward a new report is filed in: its id and name, which always agree.

    A ward the citizen picked wins. Otherwise the report goes to the ward nearest its pin. The
    reporter's home ward is never used: an issue is where its pin is, and a home ward's name
    with no ward behind it hid the issue from the local admins and sent routing state-wide.
    With no ward near the pin the report is refused (422): it used to be filed with no ward,
    outside every admin's area and on the public map, even from another country (B4).
    """
    if request.ward_id:
        ward = await session.get(Ward, request.ward_id)
        if ward is None:
            raise ResourceNotFoundError("Ward", request.ward_id)
        return ward.id, ward.name
    nearest = await find_nearest_ward(
        session, request.latitude, request.longitude, NEAREST_WARD_RADIUS_KM
    )
    if nearest is None:
        raise ValidationError("location", OUTSIDE_COVERED_AREA_MESSAGE)
    return nearest.id, nearest.name


async def report_issue(
    session: AsyncSession,
    reporter: User,
    request: IssueCreate,
    *,
    reported_at: Optional[datetime] = None,
) -> IssueResponse:
    """Save a new issue, mark it a duplicate or auto-assign it, and send the alerts.

    An SOS is urgent and escalated at once, and warns citizens within 500 m and
    the admins over its ward. ``reported_at`` dates a report written offline (sync checks its
    range), so SLA hours count from when the citizen wrote it.
    """
    await _ensure_under_daily_limit(session, reporter)
    repository = IssueRepository(session)

    ward_id, ward_name = await _resolve_report_ward(session, request)

    issue_type = request.issue_type.value
    custom_label = None
    if issue_type == "other" and request.custom_issue_type_label:
        custom_label = request.custom_issue_type_label.strip()
        if not custom_label:
            raise ValidationError(
                "custom_issue_type_label",
                "Custom type label cannot be empty when issue_type is 'other'",
            )
        await _remember_custom_type(session, custom_label, reporter.id)

    now = now_utc()
    issue = Issue(
        id=uuid.uuid4(),
        reporter_id=reporter.id,
        issue_type=issue_type,
        custom_issue_type_label=custom_label,
        severity=request.severity.value if request.severity else ISSUE_SEVERITY_DEFAULT,
        priority=(
            IssuePriority.URGENT
            if request.is_sos
            else (request.priority.value if request.priority else ISSUE_PRIORITY_DEFAULT)
        ),
        department=request.department.value if request.department else None,
        description=request.description,
        latitude=request.latitude,
        longitude=request.longitude,
        address=request.address,
        ward=ward_name,
        ward_id=ward_id,
        before_photos=[],
        after_photos=[],
        is_sos=request.is_sos,
        is_escalated=request.is_sos,
        escalated_at=now if request.is_sos else None,
        is_duplicate=False,
        is_blocked=False,
        sos_radius_notified=False,
    )
    if reported_at is not None:
        issue.created_at = reported_at

    # A citizen who was warned of a nearby report and said theirs is a different problem has
    # decided: the report was still linked as a duplicate, never assigned and announced to nobody.
    should_check_duplicates = not request.confirmed_not_duplicate
    duplicate = None
    if should_check_duplicates:
        duplicate = await repository.find_duplicate_nearby(
            issue_type, request.latitude, request.longitude, now - NEARBY_DUPLICATE_WINDOW
        ) or await repository.find_recent_in_same_ward(
            issue_type, now - SAME_WARD_DUPLICATE_WINDOW, ward_id=ward_id, ward_name=ward_name
        )
    if duplicate is not None:
        issue.is_duplicate = True
        issue.parent_issue_id = duplicate.id
    session.add(issue)
    await session.commit()
    issue_id = issue.id
    is_duplicate = issue.is_duplicate
    if not is_duplicate:
        from app.services.semantic_duplicate_service import find_duplicate_by_meaning

        # Run even when the citizen confirmed: it stores the embedding later reports match.
        parent_id = await find_duplicate_by_meaning(
            session,
            issue_id,
            request.description,
            request.latitude,
            request.longitude,
            reported_at=reported_at or now,
            user_id=reporter.id,
        )
        if parent_id is not None and should_check_duplicates:
            await _mark_duplicate(session, issue_id, parent_id)
            is_duplicate = True
    logger.info("Issue %s reported (duplicate: %s)", issue_id, is_duplicate)

    if not is_duplicate:
        await _auto_assign_new_issue(session, issue_id)
    if request.is_sos:
        await _broadcast_sos(session, issue)
    if not is_duplicate:
        await _tell_ward_subscribers(session, issue_id)
    await award_reward(session, "report", reporter.id, "report_issue", issue_id)
    return await respond_with_issue(session, issue_id, reporter)


async def _mark_duplicate(session: AsyncSession, issue_id: uuid.UUID, parent_id: uuid.UUID) -> None:
    issue = await lock_live_issue(session, issue_id)
    if issue is None:
        return
    issue.is_duplicate = True
    issue.parent_issue_id = parent_id
    await session.commit()


async def _tell_ward_subscribers(session: AsyncSession, issue_id: uuid.UUID) -> None:
    """Push to the citizens who follow the issue's ward.

    ``notify_ward_subscribers`` was never called, so subscribing to a ward told
    nobody about anything.
    """
    from app.services.notification_service import notify_ward_subscribers

    def push(sync_session: Session) -> None:
        issue = sync_session.get(Issue, issue_id)
        if issue is None:
            return
        notify_ward_subscribers(
            sync_session,
            issue,
            title=(
                f"New {build_issue_type_label(issue.issue_type, issue.custom_issue_type_label)}"
                f" issue in {issue.ward or 'a ward you follow'}"
            ),
            body=(issue.description or "")[:SUBSCRIBER_PUSH_BODY_LENGTH],
        )

    await _run_side_effect(session, "ward subscriber push", push)


def _tell_reporter_assigned(sync_session: Session, issue: Issue) -> None:
    """The reporter's notice that a worker has their issue: in the app, and by SMS.

    Only the SMS was sent, and SMS is off, so the reporter first heard of their issue when
    work started (B43). Every path that gives a waiting issue its worker calls this once.
    """
    from app.services.notification_service import notify_localized, queue_status_sms

    reporter = issue.reporter
    if reporter is None:
        return
    type_label = build_issue_type_label(issue.issue_type, issue.custom_issue_type_label)
    notify_localized(
        db=sync_session,
        user=reporter,
        key="issue_assigned",
        notification_type="status_update",
        issue_id=str(issue.id),
        action_type="open_issue",
        issue_type=type_label,
        ward=issue.ward or "your area",
    )
    queue_status_sms(
        sync_session,
        phone=reporter.phone,
        lang=reporter.language,
        sms_key="assigned",
        issue_type=type_label,
        issue_id_short=str(issue.id)[:SHORT_ID_LENGTH],
    )


async def announce_assignment(
    session: AsyncSession,
    issue_id: uuid.UUID,
    worker_id: Optional[uuid.UUID],
    *,
    is_first_assignment: bool,
) -> None:
    """Tell the worker they have the issue and, when it had no worker before, its reporter.

    For an admin's assignment by hand (assign, bulk assign, PATCH ``assigned_worker_id``). A
    reassignment from one worker to another tells only the new worker.
    """
    await notify_about_issue(
        session, "assignment", worker_id, "assignment", issue_id, notification_type="assignment"
    )
    if not is_first_assignment:
        return

    def tell_reporter(sync_session: Session) -> None:
        issue = sync_session.get(Issue, issue_id)
        if issue is not None:
            _tell_reporter_assigned(sync_session, issue)

    await _run_side_effect(session, "reporter assignment notice", tell_reporter)


async def _auto_assign_new_issue(session: AsyncSession, issue_id: uuid.UUID) -> None:
    from app.services.geo_service import auto_assign
    from app.services.notification_service import notify

    def assign_and_tell(sync_session: Session) -> None:
        issue = sync_session.get(Issue, issue_id, with_for_update=True, populate_existing=True)
        if issue is None or not _is_waiting_for_a_worker(issue):
            return
        if not auto_assign(issue, sync_session):
            return
        sync_session.commit()
        worker = issue.assigned_worker
        if worker is None:
            return
        type_label = build_issue_type_label(issue.issue_type, issue.custom_issue_type_label)
        notify(
            db=sync_session,
            user_id=str(worker.id),
            title="New task assigned",
            body=(
                f"{with_indefinite_article(type_label, is_sentence_start=True)}"
                f" issue has been assigned to you in {issue.ward or 'your area'}."
            ),
            notification_type="assignment",
            issue_id=str(issue.id),
            fcm_token=worker.fcm_token,
            action_type="view_task",
        )
        _tell_reporter_assigned(sync_session, issue)

    await _run_side_effect(session, "auto-assignment", assign_and_tell)


async def _broadcast_sos(session: AsyncSession, issue: Issue) -> None:
    """Warn citizens whose home is within 500 m, and the admins over the issue's ward and the
    super admins, once per issue."""
    from app.services.notification_service import notify, notify_localized

    users = UserRepository(session)
    nearby_citizens = [
        citizen
        for citizen in await users.list_active_citizens_in_box(
            bounding_box(issue.latitude, issue.longitude, SOS_RADIUS_KM)
        )
        if citizen.latitude is not None
        and citizen.longitude is not None
        and haversine_km(issue.latitude, issue.longitude, citizen.latitude, citizen.longitude)
        <= SOS_RADIUS_KM
    ]
    # Only the super admins were warned; the ward, taluka and district admins never were (B26).
    admins = await users.list_active_admins_over_ward(issue.ward_id)
    issue_id = issue.id

    def warn_everyone(sync_session: Session) -> None:
        for citizen in nearby_citizens:
            notify(
                db=sync_session,
                user_id=str(citizen.id),
                title="DANGER: Hazard Near You",
                body=f"Critical hazard reported near {issue.address or 'your area'}. Please avoid the area.",
                notification_type="system",
                issue_id=str(issue_id),
                fcm_token=citizen.fcm_token,
            )
        for admin in admins:
            notify_localized(
                db=sync_session,
                user=admin,
                key="sos_alert",
                notification_type="system",
                issue_id=str(issue_id),
                issue_id_short=str(issue_id)[:SHORT_ID_LENGTH],
                issue_type=build_issue_type_label(issue.issue_type, issue.custom_issue_type_label),
                address=issue.address or "Unknown",
                ward=issue.ward or "unknown",
            )
        stored = sync_session.get(Issue, issue_id)
        if stored is not None:
            stored.sos_radius_notified = True
        sync_session.commit()

    await _run_side_effect(session, "SOS broadcast", warn_everyone)
    logger.warning(
        "SOS %s: warned %d citizens and %d admins",
        issue_id,
        len(nearby_citizens),
        len(admins),
    )


def _is_waiting_for_a_worker(issue: Issue) -> bool:
    return issue.status == IssueStatus.OPEN and issue.assigned_worker_id is None


async def award_reward(
    session: AsyncSession,
    description: str,
    user_id: uuid.UUID,
    event: str,
    reference_id: uuid.UUID,
    note: Optional[str] = None,
) -> None:
    """Points for ``user_id``, keyed on ``reference_id`` so one event pays once; best effort."""
    from app.services.rewards_service import award_event

    await _run_side_effect(
        session,
        f"{description} reward",
        lambda sync_session: award_event(
            sync_session, user_id, event, reference_id=reference_id, note=note
        ),
    )


async def _award_resolution_reward(
    session: AsyncSession,
    description: str,
    user_id: uuid.UUID,
    event: str,
    issue_id: uuid.UUID,
    note: Optional[str] = None,
) -> None:
    """Points for the issue's current resolution, paid at most once per resolution."""
    from app.services.rewards_service import award_resolution

    await _run_side_effect(
        session,
        f"{description} reward",
        lambda sync_session: award_resolution(sync_session, user_id, event, issue_id, note=note),
    )


async def take_back_resolution(
    session: AsyncSession,
    issue_id: uuid.UUID,
    worker_id: Optional[uuid.UUID],
    reporter_id: Optional[uuid.UUID],
) -> None:
    """Take back what the undone resolution paid the worker and the reporter; best effort.

    Called when a resolved or closed issue goes back to open: a reopen, an admin
    moving it back, or an accepted dispute (roadmap decision of 2026-12-04). Points
    used to stay paid however often the work was undone.
    """
    from app.services.rewards_service import reverse_resolution

    for user_id in {worker_id, reporter_id} - {None}:
        await _run_side_effect(
            session,
            "resolution take-back",
            lambda sync_session, paid_user_id=user_id: reverse_resolution(
                sync_session, paid_user_id, issue_id
            ),
        )


async def notify_about_issue(
    session: AsyncSession,
    description: str,
    user_id: Optional[uuid.UUID],
    key: str,
    issue_id: uuid.UUID,
    *,
    notification_type: str,
    **template_fields,
) -> None:
    """A localized notification to ``user_id`` about the issue; best effort.

    ``notification_type`` is required here: ``notify_localized`` needs it, and a missing
    one only showed up as a logged TypeError, because side effects never raise.
    """
    if user_id is None:
        return
    from app.services.notification_service import notify_localized

    def send(sync_session: Session) -> None:
        user = sync_session.get(User, user_id)
        issue = sync_session.get(Issue, issue_id)
        if user is None or issue is None:
            return
        notify_localized(
            db=sync_session,
            user=user,
            key=key,
            notification_type=notification_type,
            issue_id=str(issue_id),
            issue_type=build_issue_type_label(issue.issue_type, issue.custom_issue_type_label),
            ward=issue.ward or "your area",
            **template_fields,
        )

    await _run_side_effect(session, description, send)


async def alert_admins_over_issue(
    session: AsyncSession,
    description: str,
    issue_id: uuid.UUID,
    ward_id: Optional[uuid.UUID],
    key: str,
    **template_fields,
) -> None:
    """A system notification to the admins over the issue's ward and the super admins.

    Worker alerts (escalation, a blocked task, a poor resolution) used to go only to the
    super admins, so the ward, taluka and district admins who act on them never heard.
    """
    for admin in await UserRepository(session).list_active_admins_over_ward(ward_id):
        await notify_about_issue(
            session,
            description,
            admin.id,
            key,
            issue_id,
            notification_type="system",
            issue_id_short=str(issue_id)[:SHORT_ID_LENGTH],
            **template_fields,
        )


async def _tell_reporter_and_followers(
    session: AsyncSession,
    issue_id: uuid.UUID,
    reporter_id: Optional[uuid.UUID],
    new_status: IssueStatus,
    *,
    key: str,
    notification_type: str,
    action_type: str,
) -> None:
    """Push to the reporter, a status SMS to the reporter, and alerts to those who bookmarked it."""
    from app.services.notification_service import notify_bookmarkers, queue_status_sms

    await notify_about_issue(
        session,
        key,
        reporter_id,
        key,
        issue_id,
        notification_type=notification_type,
        action_type=action_type,
    )

    def send_sms_and_follower_alerts(sync_session: Session) -> None:
        issue = sync_session.get(Issue, issue_id)
        if issue is None:
            return
        if issue.reporter is not None:
            queue_status_sms(
                sync_session,
                phone=issue.reporter.phone,
                lang=issue.reporter.language,
                sms_key=new_status.value,
                issue_type=build_issue_type_label(issue.issue_type, issue.custom_issue_type_label),
                issue_id_short=str(issue_id)[:SHORT_ID_LENGTH],
            )
        notify_bookmarkers(sync_session, issue, new_status.value)

    await _run_side_effect(session, f"{key} SMS and bookmark alerts", send_sms_and_follower_alerts)


async def announce_work_started(session: AsyncSession, issue_id: uuid.UUID) -> None:
    """Tell the reporter and followers that a worker started; the same on every path."""
    issue = await IssueRepository(session).find_live(issue_id)
    if issue is None:
        return
    await _tell_reporter_and_followers(
        session,
        issue_id,
        issue.reporter_id,
        IssueStatus.IN_PROGRESS,
        key="in_progress",
        notification_type="status_update",
        action_type="open_issue",
    )


async def announce_resolution(session: AsyncSession, issue_id: uuid.UUID) -> None:
    """Points and messages for a resolution, the same on every path that resolves an issue.

    The worker task route paid the worker and the reporter and told the reporter by push,
    SMS and bookmark alerts; resolving through PATCH paid nobody and sent only the push
    (B21). Each award is keyed on the issue's current resolution, so a second call pays
    nothing twice, and a resolution after a take-back is paid again.
    """
    issue = await IssueRepository(session).find_live(issue_id)
    if issue is None:
        return
    worker_id = issue.assigned_worker_id
    reporter_id = issue.reporter_id
    assigned_at = issue.assigned_at
    resolved_at = issue.resolved_at

    if worker_id is not None:
        await _award_resolution_reward(session, "resolution", worker_id, "resolve_issue", issue_id)
        # Measured from the assignment, not from updated_at, which the resolving
        # commit itself moves to the same instant as resolved_at.
        if assigned_at is not None and resolved_at is not None:
            time_taken = resolved_at - assigned_at
            if time_taken <= FAST_RESOLUTION_WINDOW:
                hours_taken = time_taken.total_seconds() / 3600
                await _award_resolution_reward(
                    session,
                    "fast resolution",
                    worker_id,
                    "fast_resolve",
                    issue_id,
                    note=f"Resolved in {hours_taken:.1f}h (< 24h)",
                )
    if reporter_id is not None:
        await _award_resolution_reward(
            session, "issue resolved", reporter_id, "issue_resolved", issue_id
        )
    await _tell_reporter_and_followers(
        session,
        issue_id,
        reporter_id,
        IssueStatus.RESOLVED,
        key="resolution",
        notification_type="resolution",
        action_type="rate_issue",
    )


# ── Photos ────────────────────────────────────────────────────────────────────


def _ensure_may_change_photos(issue: Issue, user: User, kind: str) -> None:
    """Before photos are the reporter's; after photos are the assigned worker's or a super admin's."""
    if kind == PhotoKind.BEFORE:
        if issue.reporter_id != user.id:
            raise AuthorizationError("change", "before photos (only the reporter can)")
        return
    if issue.assigned_worker_id != user.id and user.role != UserRole.ADMIN:
        raise AuthorizationError(
            "change", "after photos (only the assigned worker or an admin can)"
        )


def _ensure_room_for_photos(issue: Issue, kind: str, adding: int) -> None:
    existing = issue.before_photos if kind == PhotoKind.BEFORE else issue.after_photos
    if len(existing or []) + adding > settings.MAX_PHOTOS_PER_ISSUE:
        raise ValidationError(
            "photos",
            f"Maximum {settings.MAX_PHOTOS_PER_ISSUE} photos allowed per issue. "
            f"Current: {len(existing or [])}, requesting: {adding}",
        )


async def add_photos(
    session: AsyncSession, user: User, issue_id: uuid.UUID, kind: str, photos: list[UploadedPhoto]
) -> IssueResponse:
    """Store the photos and attach them. The first before photo is classified by AI."""
    from app.services.issue_ai_service import classify_issue
    from app.integrations.storage.storage_client import upload_image_or_raise

    issue = await IssueRepository(session).find_live(issue_id)
    if issue is None:
        raise ResourceNotFoundError("Issue", issue_id)
    _ensure_may_change_photos(issue, user, kind)
    if not photos:
        raise ValidationError("photos", "At least one photo is required")
    _ensure_room_for_photos(issue, kind, len(photos))
    # Uploads and AI classification are slow; end the read transaction so no database
    # connection waits on them. The issue is locked and read again before writing.
    await session.commit()

    uploaded_urls = []
    for photo in photos:
        validate_photo_file(photo.filename or "unknown", len(photo.content), photo.content_type)
        # Storage is a blocking client (Cloudinary or the local disk).
        url = await asyncio.to_thread(
            upload_image_or_raise,
            photo.content,
            f"{kind}_{uuid.uuid4().hex[:SHORT_ID_LENGTH]}",
            user_id=str(user.id),
            issue_id=str(issue_id),
        )
        uploaded_urls.append(url)

    classification: dict = {}
    if kind == PhotoKind.BEFORE:
        first = photos[0]
        try:
            classification = await classify_issue(
                first.content,
                first.content_type.split(";")[0].strip() or "image/jpeg",
                user_id=user.id,
            )
        except Exception:
            logger.warning(
                "AI classification failed for issue %s (not needed to save the photos)", issue_id
            )

    # Parallel uploads each appended to the list they had read, so only the last
    # request's photos survived and the photo limit could be passed.
    locked = await lock_live_issue(session, issue_id)
    if locked is None:
        raise ResourceNotFoundError("Issue", issue_id)
    _ensure_may_change_photos(locked, user, kind)
    _ensure_room_for_photos(locked, kind, len(uploaded_urls))
    if kind == PhotoKind.BEFORE:
        locked.before_photos = [*(locked.before_photos or []), *uploaded_urls]
        if classification:
            locked.ai_issue_type = classification.get("issue_type")
            locked.ai_severity = classification.get("severity")
            locked.ai_confidence = classification.get("confidence")
            locked.ai_suggested_description = classification.get("suggested_description")
    else:
        locked.after_photos = [*(locked.after_photos or []), *uploaded_urls]
    await session.commit()
    logger.info("%d %s photo(s) added to issue %s", len(uploaded_urls), kind, issue_id)
    return await respond_with_issue(session, issue_id, user)


async def remove_photo(
    session: AsyncSession, user: User, issue_id: uuid.UUID, kind: str, url: str
) -> IssueResponse:
    issue = await IssueRepository(session).find_live(issue_id)
    if issue is None:
        raise ResourceNotFoundError("Issue", issue_id)
    _ensure_may_change_photos(issue, user, kind)
    current = list((issue.before_photos if kind == PhotoKind.BEFORE else issue.after_photos) or [])
    remaining = [photo for photo in current if not is_same_photo(photo, url)]
    if len(remaining) == len(current):
        raise ResourceNotFoundError("Photo", url)
    if kind == PhotoKind.BEFORE:
        issue.before_photos = remaining
    else:
        issue.after_photos = remaining
    await session.commit()
    return await respond_with_issue(session, issue_id, user)


# ── Update ────────────────────────────────────────────────────────────────────


async def _get_issue_for_admin(
    session: AsyncSession, issue_id: uuid.UUID, admin: User, *, for_update: bool = False
) -> Issue:
    """The issue, if it is inside the admin's jurisdiction: 404 if missing, 403 if outside.
    With ``for_update`` it is locked for the rest of the transaction."""
    repository = IssueRepository(session)
    issue = (
        await lock_live_issue(session, issue_id)
        if for_update
        else await repository.find_live(issue_id)
    )
    if issue is None:
        raise ResourceNotFoundError("Issue", issue_id)
    if not await repository.is_within_admin_scope(issue_id, admin):
        raise AuthorizationError("change", "an issue outside your administrative jurisdiction")
    return issue


async def update_issue(
    session: AsyncSession, user: User, issue_id: uuid.UUID, request: IssueUpdate
) -> IssueResponse:
    """Apply the fields the caller may set; the others are ignored, as they always were.

    Citizens rate and close their own resolved issues. Workers move their own
    tasks along. Admins in scope change status, notes, priority, department and
    the assigned worker.
    """
    is_admin = user.role in ADMIN_ROLES
    if is_admin:
        issue = await _get_issue_for_admin(session, issue_id, user, for_update=True)
    else:
        found = await lock_live_issue(session, issue_id)
        if found is None:
            raise ResourceNotFoundError("Issue", issue_id)
        issue = found
    if user.role == UserRole.CITIZEN and issue.reporter_id != user.id:
        raise AuthorizationError("change", "an issue you did not report")
    if user.role == UserRole.WORKER and issue.assigned_worker_id != user.id:
        raise AuthorizationError("change", "an issue that is not assigned to you")

    was_finished = issue.status in FINISHED_ISSUE_STATUSES
    resolving_worker_id = issue.assigned_worker_id
    is_first_rating = False
    if user.role == UserRole.CITIZEN:
        if request.citizen_rating is not None:
            # A rating pays reward points, so it waits until there is work to rate.
            if issue.status not in FINISHED_ISSUE_STATUSES:
                raise ValidationError(
                    "citizen_rating", "can be given only after the issue is resolved"
                )
            is_first_rating = issue.citizen_rating is None
            issue.citizen_rating = request.citizen_rating
        if request.status == IssueStatus.CLOSED and issue.status == IssueStatus.RESOLVED:
            set_issue_status(issue, IssueStatus.CLOSED)

    if is_admin:
        if request.priority is not None:
            issue.priority = request.priority.value
        if request.department is not None:
            issue.department = request.department.value

    if user.role == UserRole.WORKER or is_admin:
        if request.status is not None:
            new_status = request.status.value
            validate_status_transition(issue.status, new_status, user.role)
            if (
                new_status == IssueStatus.RESOLVED
                and user.role == UserRole.WORKER
                and issue.priority in PRIORITIES_NEEDING_AFTER_PHOTO
                and not issue.after_photos
            ):
                raise InvalidRequestError(
                    f"After-photo is required to resolve a {issue.priority}-priority issue. "
                    "Upload via POST /issues/{id}/photos?photo_type=after first."
                )
            set_issue_status(issue, new_status)
        if request.resolution_notes is not None:
            issue.resolution_notes = request.resolution_notes

    if is_admin and request.assigned_worker_id is not None:
        # The same rule as the assign route. This path used to check only an active worker in
        # the admin's area, so it could give work to an offline worker, one taking no tasks, one
        # who had refused this issue, or one over the task limit, and could assign a closed issue.
        await ensure_assignable(session, user, issue, request.assigned_worker_id)
        issue.assigned_worker_id = request.assigned_worker_id
        set_issue_status(issue, IssueStatus.ASSIGNED)

    is_undoing_resolution = was_finished and issue.status == IssueStatus.OPEN
    if is_undoing_resolution:
        clear_resolution_feedback(issue)
    await session.commit()
    worker_id = issue.assigned_worker_id
    logger.info("Issue %s updated by user %s", issue_id, user.id)

    if is_undoing_resolution:
        await take_back_resolution(session, issue_id, resolving_worker_id, issue.reporter_id)

    if is_first_rating:
        await award_reward(session, "rating", user.id, "rate_issue", issue_id)
        if request.citizen_rating == 5 and worker_id:
            await award_reward(
                session,
                "five-star",
                worker_id,
                "five_star_rating",
                issue_id,
                note="Citizen gave 5 stars",
            )
    if is_admin and request.assigned_worker_id is not None:
        await announce_assignment(
            session, issue_id, worker_id, is_first_assignment=resolving_worker_id is None
        )
    if request.status is not None and (user.role == UserRole.WORKER or is_admin):
        if request.status == IssueStatus.RESOLVED:
            await announce_resolution(session, issue_id)
        elif request.status == IssueStatus.IN_PROGRESS:
            await announce_work_started(session, issue_id)
    if user.role == UserRole.CITIZEN and request.status == IssueStatus.CLOSED:
        await notify_about_issue(
            session,
            "closed",
            worker_id,
            "closed",
            issue_id,
            notification_type="status_update",
            issue_id_short=str(issue_id)[:SHORT_ID_LENGTH],
        )
    if user.role == UserRole.CITIZEN and request.citizen_rating is not None:
        await notify_about_issue(
            session,
            "rated",
            worker_id,
            "rated",
            issue_id,
            notification_type="status_update",
            rating=request.citizen_rating,
        )
    return await respond_with_issue(session, issue_id, user)


# ── Reopen ────────────────────────────────────────────────────────────────────


async def reopen_issue(session: AsyncSession, user: User, issue_id: uuid.UUID) -> IssueResponse:
    """Send a resolved issue back to open, clear the resolution, and find a worker again.

    The reporter may reopen their own issue and an admin any issue in their
    jurisdiction. Any admin, a ward admin included, could reopen any issue in
    the state before.
    """
    if user.role == UserRole.WORKER:
        raise AuthorizationError("reopen", "issues (workers cannot)")
    if user.role in ADMIN_ROLES:
        issue = await _get_issue_for_admin(session, issue_id, user, for_update=True)
    else:
        found = await lock_live_issue(session, issue_id)
        if found is None:
            raise ResourceNotFoundError("Issue", issue_id)
        issue = found
        if issue.reporter_id != user.id:
            raise AuthorizationError("reopen", "an issue you did not report")
    if issue.status != IssueStatus.RESOLVED:
        raise InvalidRequestError("Only resolved issues can be reopened")

    resolving_worker_id = issue.assigned_worker_id
    reporter_id = issue.reporter_id
    ward_id = issue.ward_id
    set_issue_status(issue, IssueStatus.OPEN)
    issue.assigned_worker_id = None
    if issue.resolution_notes:
        issue.resolution_notes = f"{REOPENED_NOTE_PREFIX}{issue.resolution_notes}"
    issue.ai_is_resolved = None
    issue.ai_resolution_quality = None
    issue.ai_resolution_notes = None
    clear_resolution_feedback(issue)
    await session.commit()
    logger.info("Issue %s reopened by user %s", issue_id, user.id)
    await take_back_resolution(session, issue_id, resolving_worker_id, reporter_id)

    # Only the super admins were told; the admins over the ward now are too (B26).
    await alert_admins_over_issue(session, "reopened", issue_id, ward_id, "reopened")
    await reassign_reopened_issue(session, issue_id)
    return await respond_with_issue(session, issue_id, user)


async def reassign_reopened_issue(
    session: AsyncSession, issue_id: uuid.UUID, *, should_tell_reporter: bool = True
) -> None:
    await auto_assign_waiting_issue(
        session,
        issue_id,
        description="reassignment after reopen",
        should_tell_reporter=should_tell_reporter,
    )


async def auto_assign_waiting_issue(
    session: AsyncSession,
    issue_id: uuid.UUID,
    *,
    description: str,
    notify_admins_if_unassigned: bool = True,
    should_tell_reporter: bool = True,
) -> bool:
    """Route an open, unassigned issue to a worker and tell them; whether it was assigned.

    The issue is locked first, so an admin who assigned someone in the meantime wins. The
    reporter is told too, unless the caller already tells them (a worker's rejection does).
    """
    from app.services.geo_service import auto_assign
    from app.services.notification_service import notify_localized

    assigned = False

    def assign(sync_session: Session) -> None:
        nonlocal assigned
        issue = sync_session.get(Issue, issue_id, with_for_update=True, populate_existing=True)
        if issue is None or not _is_waiting_for_a_worker(issue):
            return
        if not auto_assign(
            issue, sync_session, notify_admins_if_unassigned=notify_admins_if_unassigned
        ):
            return
        sync_session.commit()
        assigned = True
        if issue.assigned_worker is not None:
            notify_localized(
                db=sync_session,
                user=issue.assigned_worker,
                key="assignment",
                notification_type="assignment",
                issue_id=str(issue.id),
                issue_type=build_issue_type_label(issue.issue_type, issue.custom_issue_type_label),
                ward=issue.ward or "your area",
            )
        if should_tell_reporter:
            _tell_reporter_assigned(sync_session, issue)

    await _run_side_effect(session, description, assign)
    return assigned

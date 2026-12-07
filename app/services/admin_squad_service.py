"""Squads: a lead worker and assistants an admin puts on one large issue.

- The issue must be live, unfinished and in the admin's area, and every member an active
  worker in the admin's area. Before, the assistants were never checked (any text was
  stored), the lead could come from anywhere, and a resolved issue was handed back out.
- The lead takes the issue, as with assigning it by hand, unless they turned it down.
- One squad per issue, enforced by the unique index: a second create is a 409, also when
  two arrive together.
- Every member is told, through the outbox, after the squad is saved.
"""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import IssueStatus
from app.constants.issues import FINISHED_ISSUE_STATUSES
from app.core.database import flush_or_conflict
from app.core.exceptions import InvalidRequestError, ResourceNotFoundError
from app.core.logger import get_logger
from app.models.issue_squad_model import IssueSquad
from app.models.user_model import User
from app.repositories.issue_repository import IssueRepository
from app.repositories.squad_repository import SquadRepository
from app.schemas.squad_schemas import SquadCreateRequest, SquadMember, SquadResponse
from app.services.admin_issue_service import lock_issue_in_scope
from app.services.issue_command_service import notify_about_issue, set_issue_status

logger = get_logger(__name__)


async def _to_response(session: AsyncSession, squad: IssueSquad) -> SquadResponse:
    assistant_ids = [uuid.UUID(str(assistant_id)) for assistant_id in squad.assistant_ids]
    member_ids = [*([squad.lead_worker_id] if squad.lead_worker_id else []), *assistant_ids]
    people = {
        person.id: SquadMember(id=person.id, name=person.name, phone=person.phone)
        for person in await SquadRepository(session).list_people(member_ids)
    }
    return SquadResponse(
        id=squad.id,
        issue_id=squad.issue_id,
        lead_worker=people.get(squad.lead_worker_id) if squad.lead_worker_id else None,
        assistants=[people[member_id] for member_id in assistant_ids if member_id in people],
        status=squad.status,
        notes=squad.notes,
        created_at=squad.created_at,
    )


async def create_squad(
    session: AsyncSession, admin: User, issue_id: uuid.UUID, request: SquadCreateRequest
) -> SquadResponse:
    issue = await lock_issue_in_scope(session, issue_id, admin)
    if issue.status in FINISHED_ISSUE_STATUSES:
        raise InvalidRequestError("A resolved or closed issue cannot get a squad; reopen it first")
    member_ids = [request.lead_worker_id, *request.assistant_ids]
    found = await SquadRepository(session).find_active_worker_ids_in_scope(member_ids, admin)
    for member_id in member_ids:
        if member_id not in found:
            # Not found and outside the area read the same, so ids cannot be probed.
            raise ResourceNotFoundError("Worker", member_id)
    if str(request.lead_worker_id) in {str(refused) for refused in issue.rejected_by_ids or []}:
        raise InvalidRequestError("The lead worker previously rejected this issue")

    squad = IssueSquad(
        id=uuid.uuid4(),
        issue_id=issue_id,
        lead_worker_id=request.lead_worker_id,
        assistant_ids=[str(assistant_id) for assistant_id in request.assistant_ids],
        notes=request.notes,
    )
    session.add(squad)
    await flush_or_conflict(session, "This issue already has a squad")
    issue.assigned_worker_id = request.lead_worker_id
    if issue.status == IssueStatus.OPEN:
        set_issue_status(issue, IssueStatus.ASSIGNED)
    await session.flush()
    await session.refresh(squad, attribute_names=["created_at", "status"])
    response = await _to_response(session, squad)
    await session.commit()
    logger.info(
        "Admin %s created squad %s for issue %s: lead %s, %d assistant(s)",
        admin.id,
        squad.id,
        issue_id,
        request.lead_worker_id,
        len(request.assistant_ids),
    )
    for member_id in member_ids:
        await notify_about_issue(
            session, "squad", member_id, "assignment", issue_id, notification_type="assignment"
        )
    return response


async def get_squad(session: AsyncSession, admin: User, issue_id: uuid.UUID) -> SquadResponse:
    issues = IssueRepository(session)
    if await issues.find_live(issue_id) is None or not await issues.is_within_admin_scope(
        issue_id, admin
    ):
        raise ResourceNotFoundError("Issue", issue_id)
    squad = await SquadRepository(session).find_by_issue(issue_id)
    if squad is None:
        raise ResourceNotFoundError("Squad", issue_id)
    return await _to_response(session, squad)

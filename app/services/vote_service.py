"""Upvotes: anyone who may open an issue may upvote it once.

The vote row and the counter change in one transaction, the counter in SQL. When the
count reaches ``UPVOTE_ESCALATION_THRESHOLD`` on an unfinished issue, one conditional
UPDATE marks it escalated, so only one of several votes crossing the line together
alerts the admins: those of the issue's ward, taluka and district, and the super admins.
"""

import uuid
from dataclasses import dataclass
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import IssueStatus
from app.core.time import now_utc
from app.models.user_model import User
from app.repositories.user_repository import UserRepository
from app.repositories.vote_repository import VoteRepository
from app.schemas.issue_feedback_schemas import UpvoteStateResponse
from app.services.issue_command_service import award_reward, notify_about_issue
from app.services.issue_query_service import get_readable_issue

UPVOTE_ESCALATION_THRESHOLD = 10
FINISHED_STATUSES = (IssueStatus.RESOLVED, IssueStatus.CLOSED)


@dataclass(frozen=True)
class UpvoteChange:
    state: UpvoteStateResponse
    is_changed: bool


async def add_upvote(session: AsyncSession, issue_id: uuid.UUID, user: User) -> UpvoteChange:
    """Upvote the issue; a repeated upvote changes nothing."""
    issue = await get_readable_issue(session, issue_id, user)
    reporter_id: Optional[uuid.UUID] = issue.reporter_id
    ward_id: Optional[uuid.UUID] = issue.ward_id
    votes = VoteRepository(session)
    vote_id = await votes.insert_if_absent(issue_id, user.id)
    if vote_id is None:
        count = await votes.find_upvote_count(issue_id)
        return UpvoteChange(
            UpvoteStateResponse(issue_id=issue_id, upvote_count=count, user_upvoted=True), False
        )

    count = await votes.change_upvote_count(issue_id, 1)
    is_escalated = await votes.escalate_on_upvotes(
        issue_id,
        threshold=UPVOTE_ESCALATION_THRESHOLD,
        finished_statuses=FINISHED_STATUSES,
        escalated_at=now_utc(),
    )
    await session.commit()

    if reporter_id is not None and reporter_id != user.id:
        # Keyed on the vote, so every vote pays the reporter once.
        await award_reward(
            session,
            "upvote",
            reporter_id,
            "vote_received",
            vote_id,
            f"Issue received an upvote (total={count})",
        )
    if is_escalated:
        for admin in await UserRepository(session).list_active_admins_over_ward(ward_id):
            await notify_about_issue(
                session,
                "upvote escalation",
                admin.id,
                "escalation_upvotes",
                issue_id,
                issue_id_short=str(issue_id)[:8],
                upvote_count=count,
                notification_type="system",
                action_type="open_issue",
            )
    return UpvoteChange(
        UpvoteStateResponse(issue_id=issue_id, upvote_count=count, user_upvoted=True), True
    )


async def remove_upvote(session: AsyncSession, issue_id: uuid.UUID, user: User) -> UpvoteChange:
    """Take back the user's upvote; removing one that is not there changes nothing."""
    await get_readable_issue(session, issue_id, user)
    votes = VoteRepository(session)
    if not await votes.delete_if_present(issue_id, user.id):
        count = await votes.find_upvote_count(issue_id)
        return UpvoteChange(
            UpvoteStateResponse(issue_id=issue_id, upvote_count=count, user_upvoted=False), False
        )
    count = await votes.change_upvote_count(issue_id, -1)
    await session.commit()
    return UpvoteChange(
        UpvoteStateResponse(issue_id=issue_id, upvote_count=count, user_upvoted=False), True
    )

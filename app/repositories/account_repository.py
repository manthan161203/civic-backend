"""Queries over everything one user owns: for deleting an account and exporting its data.

Never commits; ``app/services/profile_service.py`` does.
"""

import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import IssueStatus
from app.models.issue_model import Issue
from app.models.issue_comment_model import IssueComment
from app.models.issue_flag_model import IssueFlag
from app.models.issue_vote_model import IssueVote
from app.models.notification_model import Notification
from app.models.reward_model import RewardTransaction, UserBadge
from app.models.ward_subscription_model import WardSubscription
from app.models.worker_complaint_model import WorkerComplaint
from app.models.worker_shift_model import WorkerShift

EXPORTED_NOTIFICATION_LIMIT = 200

# What deleting an account removes, as (model, the column holding the user id).
PERSONAL_RECORDS: tuple[tuple[Any, Any], ...] = (
    (Notification, Notification.user_id),
    (IssueComment, IssueComment.author_id),
    (IssueVote, IssueVote.user_id),
    (IssueFlag, IssueFlag.reporter_id),
    (WardSubscription, WardSubscription.user_id),
    (WorkerComplaint, WorkerComplaint.worker_id),
    (WorkerShift, WorkerShift.worker_id),
    (RewardTransaction, RewardTransaction.user_id),
    (UserBadge, UserBadge.user_id),
)


class AccountRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def delete_personal_records(self, user_id: uuid.UUID) -> dict[str, int]:
        """Delete the user's notifications, comments, votes, flags, subscriptions,
        complaints, shifts, points and badges. Returns the count per table."""
        deleted_counts = {}
        for model, owner_column in PERSONAL_RECORDS:
            result = await self.session.execute(delete(model).where(owner_column == user_id))
            deleted_counts[model.__tablename__] = int(getattr(result, "rowcount", 0) or 0)
        return deleted_counts

    async def release_open_assignments(self, worker_id: uuid.UUID) -> int:
        """Put the worker's unfinished issues back in the open pool. Returns how many."""
        released_ids = await self.session.scalars(
            update(Issue)
            .where(
                Issue.assigned_worker_id == worker_id,
                Issue.status.in_([IssueStatus.ASSIGNED, IssueStatus.IN_PROGRESS]),
            )
            .values(assigned_worker_id=None, status=IssueStatus.OPEN)
            .returning(Issue.id)
        )
        return len(released_ids.all())

    async def list_reported_issues(self, user_id: uuid.UUID) -> Sequence[Issue]:
        rows = await self.session.scalars(
            select(Issue)
            .where(Issue.reporter_id == user_id, Issue.is_deleted.is_(False))
            .order_by(Issue.created_at.desc())
        )
        return rows.all()

    async def list_recent_notifications(self, user_id: uuid.UUID) -> Sequence[Notification]:
        rows = await self.session.scalars(
            select(Notification)
            .where(Notification.user_id == user_id)
            .order_by(Notification.created_at.desc())
            .limit(EXPORTED_NOTIFICATION_LIMIT)
        )
        return rows.all()

    async def list_reward_transactions(self, user_id: uuid.UUID) -> Sequence[RewardTransaction]:
        rows = await self.session.scalars(
            select(RewardTransaction)
            .where(RewardTransaction.user_id == user_id)
            .order_by(RewardTransaction.created_at.desc())
        )
        return rows.all()

    async def list_badges(self, user_id: uuid.UUID) -> Sequence[UserBadge]:
        rows = await self.session.scalars(
            select(UserBadge)
            .where(UserBadge.user_id == user_id)
            .order_by(UserBadge.earned_at.desc())
        )
        return rows.all()

"""Satisfaction surveys. Never commits."""

import uuid
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import Select, String, case, cast, func, or_, select
from sqlalchemy.dialects.postgresql import insert

from app.models.issue_model import Issue
from app.models.satisfaction_survey_model import SatisfactionSurvey
from app.models.user_model import User
from app.repositories.base_repository import BaseRepository
from app.services.issue_access_service import restrict_to_readable_issues

SPEED_RATINGS = (1, 2, 3)


class SurveyRepository(BaseRepository[SatisfactionSurvey]):
    model = SatisfactionSurvey

    async def insert_if_absent(self, **fields: Any) -> Optional[SatisfactionSurvey]:
        """The new survey, or None when the issue already has one (one per issue)."""
        return await self.session.scalar(
            insert(SatisfactionSurvey)
            .values(id=uuid.uuid4(), **fields)
            .on_conflict_do_nothing(index_elements=["issue_id"])
            .returning(SatisfactionSurvey)
        )

    async def find_for_issue(self, issue_id: uuid.UUID) -> Optional[SatisfactionSurvey]:
        return await self.session.scalar(
            select(SatisfactionSurvey).where(SatisfactionSurvey.issue_id == issue_id)
        )

    def select_by_citizen(self, citizen_id: uuid.UUID) -> Select[Any]:
        return (
            select(SatisfactionSurvey)
            .where(SatisfactionSurvey.citizen_id == citizen_id)
            .order_by(SatisfactionSurvey.created_at.desc(), SatisfactionSurvey.id.desc())
        )

    def select_in_scope(
        self,
        admin: User,
        since: datetime,
        *,
        speed_rating: Optional[int] = None,
        is_fully_resolved: Optional[bool] = None,
        search_text: Optional[str] = None,
    ) -> Select[Any]:
        """Surveys since ``since`` on issues the admin may open, newest first; ``search_text``
        matches the feedback or the start of the issue id."""
        readable_issue_ids = restrict_to_readable_issues(select(Issue.id), admin)
        statement = select(SatisfactionSurvey).where(
            SatisfactionSurvey.issue_id.in_(readable_issue_ids),
            SatisfactionSurvey.created_at >= since,
        )
        if speed_rating is not None:
            statement = statement.where(SatisfactionSurvey.speed_rating == speed_rating)
        if is_fully_resolved is not None:
            statement = statement.where(SatisfactionSurvey.fully_resolved.is_(is_fully_resolved))
        if search_text:
            escaped = search_text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            statement = statement.where(
                or_(
                    SatisfactionSurvey.feedback.ilike(f"%{escaped}%"),
                    cast(SatisfactionSurvey.issue_id, String).ilike(f"{escaped}%"),
                )
            )
        return statement.order_by(
            SatisfactionSurvey.created_at.desc(), SatisfactionSurvey.id.desc()
        )

    async def calculate_stats(self, admin: User, since: datetime) -> dict[str, Any]:
        """Counts and the average speed rating, in SQL, over the admin's surveys since ``since``."""
        scoped = self.select_in_scope(admin, since).order_by(None).subquery()
        row = (
            await self.session.execute(
                select(
                    func.count(),
                    func.count().filter(scoped.c.fully_resolved.is_(True)),
                    func.count().filter(scoped.c.would_report_again.is_(True)),
                    func.avg(scoped.c.speed_rating),
                    *[
                        func.count(case((scoped.c.speed_rating == rating, 1)))
                        for rating in SPEED_RATINGS
                    ],
                ).select_from(scoped)
            )
        ).one()
        total, fully_resolved, would_report_again, average_speed, *speed_counts = row
        return {
            "total_responses": int(total),
            "fully_resolved_count": int(fully_resolved),
            "would_report_again_count": int(would_report_again),
            "avg_speed_rating": round(float(average_speed), 2)
            if average_speed is not None
            else None,
            "speed_breakdown": {
                str(rating): int(count)
                for rating, count in zip(SPEED_RATINGS, speed_counts, strict=True)
            },
        }

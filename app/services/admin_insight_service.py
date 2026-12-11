"""An admin's dashboard, charts and insights, and two AI write-ups, for their own area.

The numbers come from SQL over the whole area and never depend on AI. Fixed on the way:
- the dashboard counted deleted issues, "resolved today" skipped closed issues and started
  at the server's naive midnight, and "workers online" covered the whole state;
- the charts loaded every issue of the period into Python and grouped them by UTC day;
- the written summary was cached per process, so each API worker paid for its own copy.

The ward digest and the SLA-risk explanation are switched off one by one in settings.
Without GEMINI_API_KEY, or when a call fails, they return their numbers and no text.
"""

import json
import uuid
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable, Optional

from google.genai import types
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.ai import AiFeature
from app.constants.cache import AI_NARRATIVE_CACHE_SECONDS
from app.constants.issues import AI_LOW_CONFIDENCE
from app.core.config import settings
from app.core.database import end_read_transaction
from app.core.exceptions import ResourceNotFoundError
from app.core.logger import get_logger
from app.core.time import local_tz, now_utc
from app.integrations.ai import gemini_client
from app.integrations.ai.prompts import SLA_RISK_SYSTEM_PROMPT, WARD_DIGEST_SYSTEM_PROMPT
from app.integrations.cache.redis_client import get_or_compute
from app.models.issue_model import Issue
from app.models.location_model import Ward
from app.models.user_model import User
from app.repositories.admin_insight_repository import AdminInsightRepository
from app.repositories.location_repository import WardRepository
from app.schemas.admin_insight_schemas import (
    AdminAnalyticsResponse,
    AdminDashboardResponse,
    AdminInsightsResponse,
    AiQualityFigures,
    CategoryMovement,
    CountByKey,
    SlaRiskItem,
    SlaRiskResponse,
    ThroughputFigures,
    WardAnomaly,
    WardDigestFigures,
    WardDigestResponse,
)
from app.services import insight_ai_service
from app.services.issue_query_service import summarize_sla

logger = get_logger(__name__)

TOP_WARDS_LISTED = 5
TOP_TYPES_LISTED = 3
MAX_ANOMALIES = 10
# A category must move by this fraction, off at least this many issues, before it is
# called notable; otherwise going from 1 issue to 3 is a "200% surge".
MOVEMENT_THRESHOLD = 0.25
MOVEMENT_MIN_BASE = 5
WARD_DIGEST_DAYS = 7
SLA_RISK_LISTED = 20
SLA_RISK_EXPLAINED = 8
# A worker holding this many open tasks makes a task of theirs a risk.
LOADED_WORKER_TASKS = 8


class _NoText(Exception):
    """The model gave nothing; raised so the empty result is not cached."""


def _local_midnight() -> datetime:
    return now_utc().astimezone(local_tz()).replace(hour=0, minute=0, second=0, microsecond=0)


def _scope_key(admin: User) -> str:
    """Admins who see the same area share one cached summary."""
    return f"{admin.role}:{admin.ward_id}:{admin.taluka_id}:{admin.district_id}"


async def _cached_text(
    name: str, write: Callable[[], Awaitable[Optional[str]]]
) -> tuple[Optional[str], Optional[datetime]]:
    """A written summary from the cache or the model, and when it was written; never raises."""

    async def compute() -> dict[str, str]:
        text = await write()
        if not text:
            raise _NoText
        return {"text": text, "generated_at": now_utc().isoformat()}

    try:
        cached = await get_or_compute(name, AI_NARRATIVE_CACHE_SECONDS, compute)
    except _NoText:
        return None, None
    except Exception:
        # Every number is already in the response; a summary is never worth a 500.
        logger.warning("AI summary %s unavailable", name, exc_info=True)
        return None, None
    return cached["text"], datetime.fromisoformat(cached["generated_at"])


async def _write(feature: AiFeature, prompt: str, facts: Any, user_id: uuid.UUID) -> Optional[str]:
    if not settings.GEMINI_API_KEY:
        return None
    response = await gemini_client.generate(
        feature,
        settings.GEMINI_SMART_MODEL,
        [json.dumps(facts, default=str)],
        types.GenerateContentConfig(
            system_instruction=prompt,
            max_output_tokens=settings.AI_MAX_TOKENS,
            # The smart model's default thinking used the whole output cap (see insight_ai_service).
            thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW),
        ),
        user_id=user_id,
    )
    if response is None:
        return None
    return (response.text or "").strip() or None


# ── Dashboard and charts ──────────────────────────────────────────────────────


async def get_dashboard(session: AsyncSession, admin: User) -> AdminDashboardResponse:
    repository = AdminInsightRepository(session)
    counts = await repository.count_dashboard(admin, _local_midnight())
    return AdminDashboardResponse(
        total_open=counts["open"],
        total_in_progress=counts["in_progress"],
        total_resolved_today=counts["finished_since"],
        total_issues=counts["total"],
        avg_resolution_hours=counts["avg_resolution_hours"],
        total_workers_online=await repository.count_workers_online(admin),
    )


async def get_analytics(session: AsyncSession, admin: User, days: int) -> AdminAnalyticsResponse:
    repository = AdminInsightRepository(session)
    since = now_utc() - timedelta(days=days)
    local_day = func.date(func.timezone(str(local_tz()), Issue.created_at))
    by_status = await repository.count_by(admin, Issue.status, start=since)
    top_wards = await repository.count_by(admin, Issue.ward, start=since, limit=TOP_WARDS_LISTED)
    return AdminAnalyticsResponse(
        period_days=days,
        total_in_period=sum(by_status.values()),
        daily_counts=dict(
            sorted((await repository.count_by(admin, local_day, start=since)).items())
        ),
        by_type=await repository.count_by(admin, Issue.issue_type, start=since),
        by_status=by_status,
        by_priority=await repository.count_by(admin, Issue.priority, start=since),
        top_wards=[CountByKey(key=ward, count=count) for ward, count in top_wards.items()],
    )


# ── Insights ──────────────────────────────────────────────────────────────────


def _movement(current: dict[str, int], previous: dict[str, int]) -> list[CategoryMovement]:
    movement = []
    for issue_type in sorted(set(current) | set(previous)):
        now_count, then_count = current.get(issue_type, 0), previous.get(issue_type, 0)
        # A new category has no meaningful percentage, rather than "infinite growth".
        change_pct = round((now_count - then_count) / then_count * 100, 1) if then_count else None
        movement.append(
            CategoryMovement(
                issue_type=issue_type,
                current=now_count,
                previous=then_count,
                delta=now_count - then_count,
                change_pct=change_pct,
                notable=(
                    then_count >= MOVEMENT_MIN_BASE
                    and change_pct is not None
                    and abs(change_pct) >= MOVEMENT_THRESHOLD * 100
                ),
            )
        )
    return sorted(movement, key=lambda item: abs(item.delta), reverse=True)


def _anomalies(current: dict[str, int], previous: dict[str, int]) -> list[WardAnomaly]:
    anomalies = []
    for ward, now_count in current.items():
        then_count = previous.get(ward, 0)
        if then_count < MOVEMENT_MIN_BASE:
            continue
        change = (now_count - then_count) / then_count
        if abs(change) >= MOVEMENT_THRESHOLD:
            anomalies.append(
                WardAnomaly(
                    ward=ward,
                    current=now_count,
                    previous=then_count,
                    change_pct=round(change * 100, 1),
                    direction="up" if change > 0 else "down",
                )
            )
    anomalies.sort(key=lambda item: abs(item.change_pct), reverse=True)
    return anomalies[:MAX_ANOMALIES]


async def get_insights(
    session: AsyncSession, admin: User, days: int, *, with_narrative: bool = True
) -> AdminInsightsResponse:
    """Totals over the whole area: AI quality, category and ward movement, throughput."""
    repository = AdminInsightRepository(session)
    now = now_utc()
    current_start = now - timedelta(days=days)
    previous_start = current_start - timedelta(days=days)
    current = await repository.count_by(admin, Issue.issue_type, start=current_start, end=now)
    previous = await repository.count_by(
        admin, Issue.issue_type, start=previous_start, end=current_start
    )
    resolved_now = await repository.count_finished_between(admin, current_start, now)
    opened_now = sum(current.values())
    response = AdminInsightsResponse(
        period_days=days,
        period_start=current_start,
        generated_at=now,
        ai_quality=AiQualityFigures(
            **await repository.count_ai_quality(admin), low_confidence_threshold=AI_LOW_CONFIDENCE
        ),
        throughput=ThroughputFigures(
            opened=opened_now,
            resolved=resolved_now,
            resolved_previous=await repository.count_finished_between(
                admin, previous_start, current_start
            ),
            backlog_ratio=round(opened_now / resolved_now, 2) if resolved_now else None,
        ),
        movement=_movement(current, previous),
        anomalies=_anomalies(
            await repository.count_by(admin, Issue.ward, start=current_start, end=now),
            await repository.count_by(admin, Issue.ward, start=previous_start, end=current_start),
        ),
    )
    if with_narrative and settings.GEMINI_API_KEY:
        payload = response.model_dump(mode="json")
        # The model may take longer than Postgres lets a transaction sit idle.
        await end_read_transaction(session)
        response.narrative, response.narrative_generated_at = await _cached_text(
            f"insights:{_scope_key(admin)}:{days}",
            lambda: insight_ai_service.summarise_insights(payload, user_id=admin.id),
        )
    return response


# ── Ward digest ───────────────────────────────────────────────────────────────


async def get_ward_digest(
    session: AsyncSession, admin: User, ward_id: uuid.UUID
) -> WardDigestResponse:
    """One ward's last week against the week before, written up for its admins."""
    ward = await session.get(Ward, ward_id)
    repository = AdminInsightRepository(session)
    if ward is None or not await WardRepository(session).is_in_admin_scope(ward_id, admin):
        raise ResourceNotFoundError("Ward", ward_id)
    now = now_utc()
    start = now - timedelta(days=WARD_DIGEST_DAYS)
    previous_start = start - timedelta(days=WARD_DIGEST_DAYS)
    this_period = await repository.count_ward_period(admin, ward_id, start, now)
    last_period = await repository.count_ward_period(admin, ward_id, previous_start, start)
    open_issues = await repository.list_open_in_ward(admin, ward_id)
    top_types = await repository.count_by(
        admin, Issue.issue_type, start=start, end=now, limit=TOP_TYPES_LISTED
    )
    figures = WardDigestFigures(
        ward_id=ward_id,
        ward_name=ward.name,
        period_days=WARD_DIGEST_DAYS,
        opened=this_period["opened"],
        opened_previous=last_period["opened"],
        resolved=this_period["resolved"],
        resolved_previous=last_period["resolved"],
        open_now=len(open_issues),
        overdue_now=sum(
            1 for issue in open_issues if summarize_sla(issue, now).hours_remaining < 0
        ),
        avg_resolution_hours=this_period["avg_resolution_hours"],
        top_issue_types=[CountByKey(key=key, count=count) for key, count in top_types.items()],
    )
    summary, generated_at = None, None
    if settings.AI_WARD_DIGEST_ENABLED:
        facts = figures.model_dump(mode="json")
        await end_read_transaction(session)
        summary, generated_at = await _cached_text(
            f"ward-digest:{ward_id}:{now.date()}",
            lambda: _write(AiFeature.WARD_DIGEST, WARD_DIGEST_SYSTEM_PROMPT, facts, admin.id),
        )
    return WardDigestResponse(figures=figures, summary=summary, summary_generated_at=generated_at)


# ── SLA risk ──────────────────────────────────────────────────────────────────


async def get_sla_risks(session: AsyncSession, admin: User) -> SlaRiskResponse:
    """Open issues in the area closest to their SLA deadline, and why each is at risk.

    The order and the facts are computed here; the model only explains them.
    """
    repository = AdminInsightRepository(session)
    now = now_utc()
    open_issues = [issue for issue in await repository.list_open(admin) if not issue.is_escalated]
    ranked = sorted(
        ((summarize_sla(issue, now), issue) for issue in open_issues),
        key=lambda pair: pair[0].hours_remaining,
    )[:SLA_RISK_LISTED]
    worker_tasks = await repository.count_open_tasks(
        [issue.assigned_worker_id for _, issue in ranked if issue.assigned_worker_id]
    )
    items = [
        SlaRiskItem(
            issue_id=issue.id,
            id_short=summary.id_short,
            issue_type=issue.issue_type,
            priority=summary.priority,
            status=issue.status,
            ward=issue.ward,
            hours_remaining=summary.hours_remaining,
            is_unassigned=issue.assigned_worker_id is None,
            is_blocked=issue.is_blocked,
            worker_open_tasks=(
                worker_tasks.get(issue.assigned_worker_id, 0) if issue.assigned_worker_id else None
            ),
            reassignment_count=issue.reassignment_count or 0,
        )
        for summary, issue in ranked
    ]
    explanation, generated_at = None, None
    if settings.AI_SLA_RISK_ENABLED and items:
        facts = [
            {
                **item.model_dump(mode="json", exclude={"issue_id"}),
                "worker_is_loaded": (item.worker_open_tasks or 0) >= LOADED_WORKER_TASKS,
            }
            for item in items[:SLA_RISK_EXPLAINED]
        ]
        ids = ",".join(item.id_short for item in items[:SLA_RISK_EXPLAINED])
        await end_read_transaction(session)
        explanation, generated_at = await _cached_text(
            f"sla-risk:{_scope_key(admin)}:{ids}",
            lambda: _write(AiFeature.SLA_RISK, SLA_RISK_SYSTEM_PROMPT, facts, admin.id),
        )
    return SlaRiskResponse(
        items=items, explanation=explanation, explanation_generated_at=generated_at
    )

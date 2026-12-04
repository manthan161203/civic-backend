"""
Public Routes
=============
Unauthenticated endpoints for public-facing features like the
Ward Health Leaderboard. No token required.
"""

from datetime import datetime, timedelta
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.constants.cache import PUBLIC_LEADERBOARD_CACHE_SECONDS
from app.constants.issues import FINISHED_ISSUE_STATUSES, OPEN_ISSUE_STATUSES
from app.core.time import now_utc
from app.core.logger import get_logger
from app.database import get_db
from app.integrations.cache.redis_client import get_or_compute_sync
from app.models.issue_model import Issue
from app.services.utils import validate_issue_status_filter
from app.services.ward_health_service import WardStats, calculate_ward_health
from app.utils.geo_math import bounding_box

logger = get_logger("public")

router = APIRouter(prefix="/public", tags=["Public"])


@router.get("/leaderboard", response_model=List[Dict])
def ward_health_leaderboard(
    limit: int = Query(25, ge=1, le=100, description="Number of wards to return"),
    days: int = Query(30, ge=1, le=365, description="Score window in days"),
    db: Session = Depends(get_db),
):
    """Public Ward Health Leaderboard.

    Ranks wards by the ward health score (``app/services/ward_health_service.py``,
    the same formula as ``/issues/ward-health``). Higher is better, 0–100.

    Returns:
        Sorted list of ward health entries (rank, ward, score breakdown).
    """
    try:
        # Public and unauthenticated: computed at most once a minute (Redis), not per request.
        return get_or_compute_sync(
            f"public-leaderboard:{limit}:{days}",
            PUBLIC_LEADERBOARD_CACHE_SECONDS,
            lambda: _rank_wards(db, limit=limit, days=days),
        )
    except Exception as e:
        logger.error(f"Leaderboard error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to generate leaderboard.")


def _rank_wards(db: Session, *, limit: int, days: int) -> List[Dict]:
    """Every ward with at least 3 issues in the window, ranked by the ward health score."""
    cutoff = now_utc() - timedelta(days=days)

    # Aggregate per ward; the score itself is the one formula in ward_health_service.
    resolution_seconds = func.extract("epoch", Issue.resolved_at) - func.extract(
        "epoch", Issue.created_at
    )
    rows = (
        db.query(
            Issue.ward,
            func.count(Issue.id).label("total"),
            func.count(Issue.id).filter(Issue.status.in_(OPEN_ISSUE_STATUSES)).label("open_count"),
            func.count(Issue.id)
            .filter(Issue.status.in_(FINISHED_ISSUE_STATUSES))
            .label("resolved"),
            func.avg(resolution_seconds)
            .filter(Issue.status.in_(FINISHED_ISSUE_STATUSES), Issue.resolved_at.isnot(None))
            .label("avg_resolve_secs"),
            func.avg(Issue.citizen_rating).label("avg_rating"),
        )
        .filter(
            Issue.ward.isnot(None),
            Issue.ward != "",
            Issue.is_deleted == False,
            Issue.created_at >= cutoff,
        )
        .group_by(Issue.ward)
        .having(func.count(Issue.id) >= 3)  # need at least 3 issues for meaningful score
        .all()
    )

    entries = []
    for row in rows:
        stats = WardStats(
            total_issues=row.total,
            open_issues=row.open_count,
            resolved_issues=row.resolved,
            average_resolution_hours=(
                float(row.avg_resolve_secs) / 3600 if row.avg_resolve_secs else None
            ),
            average_rating=float(row.avg_rating) if row.avg_rating else None,
        )
        health = calculate_ward_health(stats)
        entries.append(
            {
                "ward": row.ward,
                "score": health.score,
                "total_issues": stats.total_issues,
                "resolved_issues": stats.resolved_issues,
                "resolution_rate": health.resolution_rate,
                "avg_resolve_hours": (
                    round(stats.average_resolution_hours, 1)
                    if stats.average_resolution_hours is not None
                    else None
                ),
                "speed_score": health.speed_score,
                "avg_rating": (
                    round(stats.average_rating, 2) if stats.average_rating is not None else None
                ),
                "rating_score": health.rating_score,
            }
        )

    # Sort by composite score descending
    entries.sort(key=lambda x: x["score"], reverse=True)
    entries = entries[:limit]

    # Add rank
    for i, entry in enumerate(entries, 1):
        entry["rank"] = i

    logger.info(f"Leaderboard computed: {len(entries)} wards, {days}-day window")
    return entries


# ── Public Issue Map (#15) ───────────────────────────────────────────────────


class PublicIssueMarker(BaseModel):
    """Anonymized issue marker for the public map."""

    id: str
    issue_type: str
    custom_issue_type_label: Optional[str] = None
    severity: str
    status: str
    latitude: float
    longitude: float
    ward: Optional[str] = None
    upvote_count: int = 0
    created_at: datetime


@router.get("/issues/map", response_model=List[PublicIssueMarker])
def public_issue_map(
    lat: Optional[float] = Query(None, description="Center latitude for bounding box"),
    lng: Optional[float] = Query(None, description="Center longitude for bounding box"),
    radius_km: float = Query(5.0, le=50.0, description="Search radius in km (default 5, max 50)"),
    issue_type: Optional[str] = Query(None, description="Filter by issue type"),
    status_filter: Optional[str] = Query(None, alias="status", description="Filter by status"),
    limit: int = Query(200, ge=1, le=500, description="Max markers to return"),
    db: Session = Depends(get_db),
):
    """Public issue map — returns anonymized issue markers (no auth required).

    Shows active issues on a map for transparency. No personal data is exposed.
    Optionally filter by location (lat/lng + radius), issue_type, or status.

    Returns:
        List of anonymized issue markers with location, type, severity, and status.
    """

    # Before the try: its `except Exception` would turn the 422 into a 500.
    validate_issue_status_filter(status_filter)

    try:
        query = db.query(Issue).filter(
            Issue.is_deleted == False,
            Issue.status != "closed",
        )

        if lat is not None and lng is not None:
            box = bounding_box(lat, lng, radius_km)
            query = query.filter(
                Issue.latitude.between(box.min_latitude, box.max_latitude),
                Issue.longitude.between(box.min_longitude, box.max_longitude),
            )

        if issue_type:
            query = query.filter(Issue.issue_type == issue_type)
        if status_filter:
            query = query.filter(Issue.status == status_filter)

        issues = query.order_by(Issue.created_at.desc()).limit(limit).all()

        markers = []
        for issue in issues:
            markers.append(
                PublicIssueMarker(
                    id=str(issue.id)[:8],  # short ID only — no full UUID exposed
                    issue_type=issue.issue_type,
                    custom_issue_type_label=issue.custom_issue_type_label,
                    severity=issue.severity,
                    status=issue.status,
                    latitude=issue.latitude,
                    longitude=issue.longitude,
                    ward=issue.ward,
                    upvote_count=issue.upvote_count,
                    created_at=issue.created_at,
                )
            )

        logger.info(f"Public map served: {len(markers)} markers")
        return markers
    except Exception as e:
        logger.error(f"Public map error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to load public issue map.")

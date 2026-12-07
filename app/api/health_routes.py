"""Health probes: unversioned and outside the envelope, because orchestrators read them."""

from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import UserRole
from app.core.config import settings
from app.core.database import get_async_session
from app.core.deps import require_role_async
from app.core.rate_limit import limiter
from app.core.time import now_utc
from app.models.user_model import User
from app.services import health_service

router = APIRouter(tags=["Health"])

NOT_FOUND = {"detail": "Not found"}


def _now() -> str:
    return now_utc().isoformat()


@router.get("/", summary="The API is up and its database answers")
@limiter.exempt
async def root(session: AsyncSession = Depends(get_async_session)) -> Any:
    if not await health_service.is_database_reachable(session):
        return JSONResponse(
            status_code=503, content={"status": "error", "database": "disconnected"}
        )
    return {"status": "ok", "message": "Civic API running", "database": "connected"}


@router.get("/health/live", summary="Liveness: the process is running")
@limiter.exempt
async def live() -> dict[str, Any]:
    return {"status": "alive", "timestamp": _now()}


@router.get(
    "/health/ready",
    summary="Readiness: the database answers",
    responses={503: {"description": "The database does not answer"}},
)
@limiter.exempt
async def ready(session: AsyncSession = Depends(get_async_session)) -> Any:
    if not await health_service.is_database_reachable(session):
        return JSONResponse(
            status_code=503,
            content={
                "status": "not_ready",
                "timestamp": _now(),
                "database": "disconnected",
                "detail": "Database unavailable",
            },
        )
    return {"status": "ready", "timestamp": _now(), "database": "connected"}


@router.get("/health/", summary="Overall: live, and whether the database answers")
@limiter.exempt
async def overall(session: AsyncSession = Depends(get_async_session)) -> dict[str, Any]:
    is_database_ok = await health_service.is_database_reachable(session)
    return {
        "status": "healthy" if is_database_ok else "unhealthy",
        "checks": {"ready": is_database_ok, "live": True, "database": is_database_ok},
        "timestamp": _now(),
    }


@router.get(
    "/health/integrity",
    summary="Super admin: rows that break a data invariant (scans whole tables)",
    responses={401: {"description": "Not signed in"}, 403: {"description": "Not super admin"}},
)
async def integrity(
    _admin: User = Depends(require_role_async(UserRole.ADMIN)),
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    report = await health_service.check_integrity(session)
    return {
        "status": report.status,
        "database": "connected" if report.is_database_connected else "disconnected",
        "checks": {"passed": report.checks_passed, "failed": report.checks_failed},
        "issues": report.warnings or None,
        "timestamp": _now(),
    }


@router.get("/health/pool", summary="Connection pool statistics, when enabled")
async def pool() -> Any:
    """Gated on POOL_HEALTH_ENDPOINT_ENABLED, which defaults off in production."""
    if not settings.POOL_HEALTH_ENDPOINT_ENABLED:
        return JSONResponse(status_code=404, content=NOT_FOUND)
    from app.services.pool_health_service import get_pool_health

    return get_pool_health()

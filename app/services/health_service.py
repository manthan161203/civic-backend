"""Liveness, readiness and a data-consistency report.

- Readiness pings the database on the async session. The old probe was ``async def`` but
  ran a blocking query on the event loop, so a slow database stalled every request.
- The integrity report's soft-delete check asked for a "deleted" status the issue enum does
  not have, so it failed on every call and the report always read "degraded". A deleted
  issue is now checked for its deletion time instead.
"""

from dataclasses import dataclass, field

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logger import get_logger
from app.repositories.health_repository import HealthRepository

logger = get_logger(__name__)


@dataclass
class IntegrityReport:
    is_database_connected: bool
    checks_passed: int = 0
    checks_failed: int = 0
    warnings: list[str] = field(default_factory=list)

    @property
    def status(self) -> str:
        if not self.is_database_connected:
            return "unhealthy"
        return "degraded" if self.checks_failed or self.warnings else "healthy"


async def is_database_reachable(session: AsyncSession) -> bool:
    try:
        await HealthRepository(session).ping()
    except (SQLAlchemyError, OSError) as error:
        logger.warning("Readiness: database unreachable: %s", error)
        return False
    return True


async def check_integrity(session: AsyncSession) -> IntegrityReport:
    """Counts rows that break an invariant; any failure is logged and reported as a fixed line."""
    if not await is_database_reachable(session):
        return IntegrityReport(is_database_connected=False, checks_failed=1)
    report = IntegrityReport(is_database_connected=True, checks_passed=1)
    repository = HealthRepository(session)
    checks = (
        (
            "issues assigned to workers that no longer exist",
            repository.count_assigned_to_missing_workers,
        ),
        ("deleted issues with no deletion time", repository.count_deleted_without_a_time),
    )
    for description, count_rows in checks:
        try:
            found = await count_rows()
        except SQLAlchemyError as error:
            logger.error("Integrity check failed: %s: %s", description, error, exc_info=True)
            report.checks_failed += 1
            report.warnings.append(f"Check failed: {description}")
            await session.rollback()
            continue
        report.checks_passed += 1
        if found:
            report.warnings.append(f"{found} {description}")
    return report

"""Override grants: the super admin lets a sub-admin act in another ward, taluka or district.

A grant now takes effect. The scope helpers in ``app/core/deps.py`` (``apply_admin_scope``,
``user_scope_filter``) and ``WardRepository.is_in_admin_scope`` allow every live grant
alongside the admin's own area. Before this PR the grants were stored and listed, but no
check read them. A grant is validated (an active sub-admin, a place that exists at the
level named, a duration between one minute and 30 days, or none for until revoked), and
every grant and revocation is written to the audit trail.
"""

import uuid
from datetime import timedelta
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError, ResourceNotFoundError
from app.core.logger import get_logger
from app.core.pagination import PageParams, build_page
from app.core.time import now_utc
from app.models.admin_override_log_model import AdminOverrideLog
from app.models.admin_override_model import AdminOverride
from app.models.location_model import District, Taluka, Ward
from app.models.user_model import User
from app.repositories.admin_account_repository import SUB_ADMIN_ROLES
from app.repositories.admin_override_repository import AdminOverrideRepository
from app.repositories.user_repository import UserRepository
from app.schemas.admin_override_schemas import (
    OverrideGrantRequest,
    OverrideLogEntryResponse,
    OverrideResponse,
)
from app.schemas.api_response_schemas import PageResponse

logger = get_logger(__name__)

PLACE_MODELS = {"ward": Ward, "taluka": Taluka, "district": District}
UNKNOWN_ADMIN_NAME = "Unknown"
GRANT_EVENT = "override_grant"
REVOKE_EVENT = "override_revoke"


def _to_response(override: AdminOverride, admin_name: Optional[str]) -> OverrideResponse:
    return OverrideResponse(
        id=override.id,
        granted_to_admin_id=override.granted_to_admin_id,
        # A grant whose grantee was deleted is exactly what an audit should still show.
        admin_name=admin_name or UNKNOWN_ADMIN_NAME,
        scope_level=override.scope_level,  # type: ignore[arg-type]
        target_scope_id=override.target_scope_id,
        reason=override.reason,
        override_until=override.override_until,
        revoked_at=override.revoked_at,
        created_at=override.created_at,
    )


def _log(override: AdminOverride, admin: User, event: str) -> AdminOverrideLog:
    return AdminOverrideLog(
        admin_id=admin.id,
        admin_role=admin.role,
        target_scope=f"{override.scope_level}:{override.target_scope_id}",
        reason=override.reason,
        accessed_resource_type=event,
        accessed_resource_id=override.id,
        override_until=override.override_until,
    )


async def grant_override(
    session: AsyncSession, granted_by: User, request: OverrideGrantRequest
) -> OverrideResponse:
    target = await UserRepository(session).find_active_by_id(request.target_admin_id)
    if target is None or target.role not in SUB_ADMIN_ROLES:
        raise ResourceNotFoundError("Admin", request.target_admin_id)
    if await session.get(PLACE_MODELS[request.scope_level], request.target_scope_id) is None:
        raise ResourceNotFoundError(request.scope_level.capitalize(), request.target_scope_id)
    override = AdminOverride(
        id=uuid.uuid4(),
        granted_by_admin_id=granted_by.id,
        granted_to_admin_id=target.id,
        scope_level=request.scope_level,
        target_scope_id=request.target_scope_id,
        reason=request.reason,
        override_until=(
            now_utc() + timedelta(minutes=request.duration_minutes)
            if request.duration_minutes
            else None
        ),
    )
    session.add(override)
    session.add(_log(override, target, GRANT_EVENT))
    await session.flush()
    await session.refresh(override)
    response = _to_response(override, target.name)
    await session.commit()
    logger.info(
        "Admin %s granted %s %s:%s until %s",
        granted_by.id,
        target.id,
        request.scope_level,
        request.target_scope_id,
        override.override_until or "revoked",
    )
    return response


async def list_live_overrides(
    session: AsyncSession, page: PageParams, *, admin_id: Optional[uuid.UUID] = None
) -> PageResponse[OverrideResponse]:
    repository = AdminOverrideRepository(session)
    rows, total = await repository.list_rows(
        repository.select_live(admin_id=admin_id), offset=page.offset, limit=page.size
    )
    return build_page([_to_response(override, name) for override, name in rows], total, page)


async def revoke_override(
    session: AsyncSession, revoked_by: User, override_id: uuid.UUID
) -> OverrideResponse:
    override = await AdminOverrideRepository(session).find_for_update(override_id)
    if override is None:
        raise ResourceNotFoundError("Override", override_id)
    if override.revoked_at is not None:
        raise ConflictError("This override is already revoked")
    override.revoked_at = now_utc()
    override.revoked_by = revoked_by.id
    grantee = await session.get(User, override.granted_to_admin_id)
    if grantee is not None:
        session.add(_log(override, grantee, REVOKE_EVENT))
    response = _to_response(override, grantee.name if grantee else None)
    await session.commit()
    logger.info("Admin %s revoked override %s", revoked_by.id, override_id)
    return response


async def list_audit_log(
    session: AsyncSession, page: PageParams, *, admin_id: Optional[uuid.UUID] = None
) -> PageResponse[OverrideLogEntryResponse]:
    repository = AdminOverrideRepository(session)
    rows, total = await repository.list_rows(
        repository.select_log(admin_id=admin_id), offset=page.offset, limit=page.size
    )
    now = now_utc()
    entries = [
        OverrideLogEntryResponse(
            id=entry.id,
            admin_id=entry.admin_id,
            admin_role=entry.admin_role,
            target_scope=entry.target_scope,
            accessed_resource_type=entry.accessed_resource_type,
            reason=entry.reason,
            created_at=entry.created_at,
            expires_at=entry.override_until,
            is_active=entry.override_until is None or entry.override_until > now,
        )
        for (entry,) in rows
    ]
    return build_page(entries, total, page)

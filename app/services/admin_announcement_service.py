"""Announcements as admins post and manage them.

- The place matching the scope is required and must lie in the admin's area
  (``location_service.resolve_place_in_admin_scope``); the places above it are filled in.
  Before, any admin could post to any ward, taluka or district, and a ward, taluka or
  district announcement with no place was pushed to every citizen in the state.
- Only the super admin posts state-wide. Only the author or the super admin edits or deletes.
- The push goes out from the jobs process (``push_dispatched_at`` stays NULL until then), and
  an edit never sends it again.
"""

import uuid
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import LocationLevel, UserRole
from app.core.exceptions import (
    AuthorizationError,
    InvalidRequestError,
    ResourceNotFoundError,
    ValidationError,
)
from app.core.logger import get_logger
from app.core.pagination import PageParams, build_page
from app.core.time import now_utc
from app.models.announcement_model import Announcement
from app.models.user_model import User
from app.repositories.announcement_repository import AnnouncementRepository
from app.repositories.location_repository import WardRepository
from app.schemas.admin_announcement_schemas import (
    AdminAnnouncementResponse,
    AnnouncementCreateRequest,
    AnnouncementUpdateRequest,
)
from app.schemas.api_response_schemas import PageResponse
from app.services.location_service import resolve_place_in_admin_scope

logger = get_logger(__name__)

STATE_SCOPE = "state"


async def create_announcement(
    session: AsyncSession, admin: User, request: AnnouncementCreateRequest
) -> AdminAnnouncementResponse:
    ward_id: Optional[uuid.UUID] = None
    taluka_id: Optional[uuid.UUID] = None
    district_id: Optional[uuid.UUID] = None
    if request.scope == STATE_SCOPE:
        if admin.role != UserRole.ADMIN:
            raise AuthorizationError("post", "a state-wide announcement")
    else:
        place_id = {
            LocationLevel.WARD: request.ward_id,
            LocationLevel.TALUKA: request.taluka_id,
            LocationLevel.DISTRICT: request.district_id,
        }[LocationLevel(request.scope)]
        if place_id is None:
            raise ValidationError(
                f"{request.scope}_id", f"is required for a {request.scope} announcement"
            )
        ward_id, taluka_id, district_id = await resolve_place_in_admin_scope(
            session, admin, request.scope, place_id
        )
    announcement = Announcement(
        id=uuid.uuid4(),
        title=request.title,
        body=request.body,
        author_id=admin.id,
        scope=request.scope,
        ward_id=ward_id,
        taluka_id=taluka_id,
        district_id=district_id,
        expires_at=request.expires_at,
        location_lat=request.location_lat,
        location_lng=request.location_lng,
        # NULL until the jobs process has sent the push.
        push_dispatched_at=None,
    )
    session.add(announcement)
    await session.flush()
    await session.refresh(announcement)
    response = AdminAnnouncementResponse.model_validate(announcement)
    await session.commit()
    logger.info("Admin %s posted announcement %s (%s)", admin.id, announcement.id, request.scope)
    return response


async def list_for_admin(
    session: AsyncSession, admin: User, page: PageParams, *, active_only: bool = True
) -> PageResponse[AdminAnnouncementResponse]:
    own_taluka_id, own_district_id = admin.taluka_id, admin.district_id
    if admin.ward_id is not None:
        place = await WardRepository(session).find_place_ids(admin.ward_id)
        if place is not None:
            own_taluka_id, own_district_id = place
    repository = AnnouncementRepository(session)
    announcements, total = await repository.list_page(
        repository.select_for_admin(
            admin,
            own_taluka_id=own_taluka_id,
            own_district_id=own_district_id,
            live_at=now_utc() if active_only else None,
        ),
        offset=page.offset,
        limit=page.size,
    )
    return build_page(
        [AdminAnnouncementResponse.model_validate(item) for item in announcements], total, page
    )


async def _get_own_announcement(
    session: AsyncSession, admin: User, announcement_id: uuid.UUID, action: str
) -> Announcement:
    announcement = await AnnouncementRepository(session).find_for_update(announcement_id)
    if announcement is None:
        raise ResourceNotFoundError("Announcement", announcement_id)
    if announcement.author_id != admin.id and admin.role != UserRole.ADMIN:
        raise AuthorizationError(action, "an announcement you did not post")
    return announcement


async def update_announcement(
    session: AsyncSession,
    admin: User,
    announcement_id: uuid.UUID,
    request: AnnouncementUpdateRequest,
) -> AdminAnnouncementResponse:
    """Text, expiry or map pin; ``push_dispatched_at`` is left alone, so no one is told twice."""
    changes = request.model_dump(exclude_unset=True)
    if not changes:
        raise InvalidRequestError("No fields to update")
    announcement = await _get_own_announcement(session, admin, announcement_id, "edit")
    for field_name, value in changes.items():
        setattr(announcement, field_name, value)
    await session.flush()
    await session.refresh(announcement)
    response = AdminAnnouncementResponse.model_validate(announcement)
    await session.commit()
    logger.info("Admin %s edited announcement %s (%s)", admin.id, announcement_id, sorted(changes))
    return response


async def delete_announcement(
    session: AsyncSession, admin: User, announcement_id: uuid.UUID
) -> None:
    announcement = await _get_own_announcement(session, admin, announcement_id, "delete")
    await session.delete(announcement)
    await session.commit()
    logger.info("Admin %s deleted announcement %s", admin.id, announcement_id)

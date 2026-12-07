"""Announcements a reader should see: the state's, and their places'.

A reader's places are their own ward with its taluka and district, plus, for a citizen,
the wards they follow. The mobile app asks without naming a place, and the old route then
returned only state-wide announcements, so a citizen never saw one for their own ward,
taluka or district in the list. Naming a place still works: a citizen may name their own
ward or one they follow (403 otherwise, and for a taluka or district); staff may name any.
"""

import uuid
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import UserRole
from app.core.exceptions import AuthorizationError
from app.core.pagination import PageParams, build_page
from app.core.time import now_utc
from app.models.user_model import User
from app.repositories.announcement_repository import AnnouncementRepository
from app.repositories.location_repository import WardRepository
from app.repositories.ward_subscription_repository import WardSubscriptionRepository
from app.schemas.announcement_schemas import AnnouncementResponse
from app.schemas.api_response_schemas import PageResponse


async def _own_places(
    session: AsyncSession, user: User
) -> tuple[set[uuid.UUID], set[uuid.UUID], set[uuid.UUID]]:
    """The reader's wards, talukas and districts: home, recorded, and followed wards."""
    ward_ids = {ward_id for ward_id in (user.ward_id,) if ward_id}
    taluka_ids = {taluka_id for taluka_id in (user.taluka_id,) if taluka_id}
    district_ids = {district_id for district_id in (user.district_id,) if district_id}
    if user.ward_id:
        place = await WardRepository(session).find_place_ids(user.ward_id)
        if place is not None:
            taluka_ids.add(place[0])
            district_ids.add(place[1])
    if user.role == UserRole.CITIZEN:
        ward_ids.update(await WardSubscriptionRepository(session).list_ward_ids(user.id))
    return ward_ids, taluka_ids, district_ids


async def _named_places(
    session: AsyncSession,
    user: User,
    ward_id: Optional[uuid.UUID],
    taluka_id: Optional[uuid.UUID],
    district_id: Optional[uuid.UUID],
) -> tuple[set[uuid.UUID], set[uuid.UUID], set[uuid.UUID]]:
    if user.role == UserRole.CITIZEN:
        if taluka_id or district_id:
            raise AuthorizationError("view", "taluka or district announcements by name")
        if ward_id and ward_id != user.ward_id:
            followed = await WardSubscriptionRepository(session).list_ward_ids(user.id)
            if ward_id not in followed:
                raise AuthorizationError("view", "announcements of a ward you do not follow")
    return (
        {ward_id} if ward_id else set(),
        {taluka_id} if taluka_id else set(),
        {district_id} if district_id else set(),
    )


async def list_for_reader(
    session: AsyncSession,
    user: User,
    page: PageParams,
    *,
    ward_id: Optional[uuid.UUID] = None,
    taluka_id: Optional[uuid.UUID] = None,
    district_id: Optional[uuid.UUID] = None,
) -> PageResponse[AnnouncementResponse]:
    if ward_id or taluka_id or district_id:
        wards, talukas, districts = await _named_places(
            session, user, ward_id, taluka_id, district_id
        )
    else:
        wards, talukas, districts = await _own_places(session, user)
    repository = AnnouncementRepository(session)
    rows, total = await repository.list_page_with_ward_names(
        repository.select_live_for_places(
            now_utc(), ward_ids=wards, taluka_ids=talukas, district_ids=districts
        ),
        offset=page.offset,
        limit=page.size,
    )
    items = [
        AnnouncementResponse(
            id=announcement.id,
            title=announcement.title,
            body=announcement.body,
            scope=announcement.scope,
            ward_id=announcement.ward_id,
            ward_name=ward_name,
            taluka_id=announcement.taluka_id,
            district_id=announcement.district_id,
            location_lat=announcement.location_lat,
            location_lng=announcement.location_lng,
            expires_at=announcement.expires_at,
            created_at=announcement.created_at,
            updated_at=announcement.updated_at,
        )
        for announcement, ward_name in rows
    ]
    return build_page(items, total, page)

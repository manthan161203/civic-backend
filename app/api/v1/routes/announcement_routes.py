"""``/api/v1/announcements``: announcements for the state and the reader's places."""

import uuid
from typing import Any, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_async_session
from app.core.deps import get_current_user_async
from app.core.pagination import PageParams, get_page_params
from app.models.user_model import User
from app.schemas.announcement_schemas import AnnouncementResponse
from app.schemas.api_response_schemas import ApiResponse, PageResponse
from app.services import announcement_service

router = APIRouter(prefix="/announcements", tags=["Announcements"])

RESPONSES: dict[int | str, dict[str, Any]] = {
    401: {"description": "Not signed in"},
    403: {"description": "A citizen named a taluka, a district, or a ward they do not follow"},
}


@router.get(
    "",
    response_model=ApiResponse[PageResponse[AnnouncementResponse]],
    summary="Live announcements: the state's and your places', or a place you name",
    responses=RESPONSES,
)
async def list_announcements(
    ward_id: Optional[uuid.UUID] = Query(None),
    taluka_id: Optional[uuid.UUID] = Query(None),
    district_id: Optional[uuid.UUID] = Query(None),
    page: PageParams = Depends(get_page_params),
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[PageResponse[AnnouncementResponse]]:
    announcements = await announcement_service.list_for_reader(
        session,
        current_user,
        page,
        ward_id=ward_id,
        taluka_id=taluka_id,
        district_id=district_id,
    )
    return ApiResponse(data=announcements)

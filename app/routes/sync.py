"""Legacy offline sync path: an adapter over ``sync_service`` (use ``/api/v1/sync``)."""

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_async_session
from app.core.deps import get_current_user_async
from app.models.user_model import User
from app.schemas.sync_schemas import SyncRequest, SyncResponse
from app.services import sync_service

router = APIRouter(prefix="/sync", tags=["Offline Sync"])


@router.post("", response_model=SyncResponse, summary="Legacy: use POST /api/v1/sync")
async def sync_offline_actions(
    body: SyncRequest,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> SyncResponse:
    return await sync_service.sync_actions(session, current_user, body)

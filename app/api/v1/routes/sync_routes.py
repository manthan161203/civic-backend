"""``/api/v1/sync``: replay actions the app queued offline."""

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_async_session
from app.core.deps import get_current_user_async
from app.models.user_model import User
from app.schemas.api_response_schemas import ApiResponse
from app.schemas.sync_schemas import SyncRequest, SyncResponse
from app.services import sync_service

router = APIRouter(prefix="/sync", tags=["Offline sync"])


@router.post(
    "",
    response_model=ApiResponse[SyncResponse],
    summary="Apply up to 50 queued actions in order; each succeeds or fails on its own",
    responses={
        401: {"description": "Not signed in"},
        422: {"description": "No actions, more than 50, or a malformed action"},
    },
)
async def sync_actions(
    body: SyncRequest,
    user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[SyncResponse]:
    return ApiResponse(data=await sync_service.sync_actions(session, user, body))

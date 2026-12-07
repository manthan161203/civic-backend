"""``/api/v1/admin/workers/leaderboard``: the leaderboard of workers in the admin's area."""

from typing import Any, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import ADMIN_ROLES
from app.core.database import get_async_session
from app.core.deps import require_role_async
from app.core.pagination import PageParams, build_page, get_page_params
from app.models.user_model import User
from app.schemas.api_response_schemas import ApiResponse, PageResponse
from app.schemas.reward_schemas import AdminWorkerLeaderboardEntryResponse
from app.services import leaderboard_service

router = APIRouter(prefix="/admin/workers", tags=["Admin: rewards"])

ADMIN_ONLY: dict[int | str, dict[str, Any]] = {
    401: {"description": "Not signed in"},
    403: {"description": "Not an admin"},
}


@router.get(
    "/leaderboard",
    response_model=ApiResponse[PageResponse[AdminWorkerLeaderboardEntryResponse]],
    summary="Workers in the admin's jurisdiction ranked by ledger points, with workload",
    responses={**ADMIN_ONLY, 422: {"description": "days outside 1-365"}},
)
async def list_worker_leaderboard(
    days: Optional[int] = Query(None, ge=1, le=365),
    page: PageParams = Depends(get_page_params),
    admin: User = Depends(require_role_async(*ADMIN_ROLES)),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[PageResponse[AdminWorkerLeaderboardEntryResponse]]:
    entries, total = await leaderboard_service.list_admin_worker_leaderboard(
        session, admin, offset=page.offset, limit=page.size, days=days
    )
    return ApiResponse(data=build_page(entries, total, page))

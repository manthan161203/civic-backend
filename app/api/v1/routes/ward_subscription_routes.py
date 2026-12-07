"""``/api/v1/me/ward-subscriptions``: the wards a citizen follows for new issues."""

import uuid
from typing import Any

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import UserRole
from app.core.database import get_async_session
from app.core.deps import require_role_async
from app.models.user_model import User
from app.schemas.api_response_schemas import ApiResponse
from app.schemas.ward_subscription_schemas import WardSubscriptionResponse
from app.services import ward_subscription_service

router = APIRouter(prefix="/me/ward-subscriptions", tags=["Ward subscriptions"])

require_citizen = require_role_async(UserRole.CITIZEN)

CITIZEN_ONLY: dict[int | str, dict[str, Any]] = {
    401: {"description": "Not signed in"},
    403: {"description": "Not a citizen"},
}


@router.get(
    "",
    response_model=ApiResponse[list[WardSubscriptionResponse]],
    summary="The wards you follow",
    responses=CITIZEN_ONLY,
)
async def list_subscriptions(
    citizen: User = Depends(require_citizen),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[list[WardSubscriptionResponse]]:
    return ApiResponse(data=await ward_subscription_service.list_subscriptions(session, citizen))


@router.put(
    "/{ward_id}",
    response_model=ApiResponse[WardSubscriptionResponse],
    summary="Follow a ward; following it again changes nothing",
    responses={
        **CITIZEN_ONLY,
        400: {"description": "You already follow the most wards allowed"},
        404: {"description": "No such ward"},
    },
)
async def subscribe(
    ward_id: uuid.UUID,
    citizen: User = Depends(require_citizen),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[WardSubscriptionResponse]:
    subscription, _ = await ward_subscription_service.subscribe(session, citizen, ward_id)
    return ApiResponse(data=subscription)


@router.delete(
    "/{ward_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Stop following a ward",
    responses={**CITIZEN_ONLY, 404: {"description": "You do not follow that ward"}},
)
async def unsubscribe(
    ward_id: uuid.UUID,
    citizen: User = Depends(require_citizen),
    session: AsyncSession = Depends(get_async_session),
) -> None:
    await ward_subscription_service.unsubscribe(session, citizen, ward_id)

"""Wards a citizen follows; they get a push for each new issue reported there.

At most ``MAX_WARD_SUBSCRIPTIONS`` per citizen. The limit was counted and then the row
inserted, so parallel requests could each pass it; the citizen's row is now locked while
the count is taken.
"""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import InvalidRequestError, ResourceNotFoundError
from app.core.logger import get_logger
from app.models.location_model import Ward
from app.models.user_model import User
from app.repositories.ward_subscription_repository import WardSubscriptionRepository
from app.schemas.ward_subscription_schemas import WardSubscriptionResponse

logger = get_logger(__name__)

MAX_WARD_SUBSCRIPTIONS = 10


async def list_subscriptions(session: AsyncSession, user: User) -> list[WardSubscriptionResponse]:
    rows = await WardSubscriptionRepository(session).list_with_wards(user.id)
    return [
        WardSubscriptionResponse(
            ward_id=subscription.ward_id,
            ward_name=ward_name,
            ward_number=ward_number,
            subscribed_at=subscription.created_at,
        )
        for subscription, ward_name, ward_number in rows
    ]


async def subscribe(
    session: AsyncSession, user: User, ward_id: uuid.UUID
) -> tuple[WardSubscriptionResponse, bool]:
    """Follow the ward; the subscription, and whether it is new."""
    ward = await session.get(Ward, ward_id)
    if ward is None:
        raise ResourceNotFoundError("Ward", ward_id)
    repository = WardSubscriptionRepository(session)
    await repository.lock_subscriber(user.id)
    existing = await repository.find(user.id, ward_id)
    is_new = existing is None
    if is_new:
        if await repository.count(user.id) >= MAX_WARD_SUBSCRIPTIONS:
            raise InvalidRequestError(
                f"Maximum {MAX_WARD_SUBSCRIPTIONS} ward subscriptions allowed"
            )
        await repository.add(user.id, ward_id)
    subscription = await repository.find(user.id, ward_id)
    if subscription is None:
        raise ResourceNotFoundError("Subscription", ward_id)
    response = WardSubscriptionResponse(
        ward_id=ward_id,
        ward_name=ward.name,
        ward_number=ward.ward_number,
        subscribed_at=subscription.created_at,
    )
    await session.commit()
    if is_new:
        logger.info("Citizen %s subscribed to ward %s", user.id, ward_id)
    return response, is_new


async def unsubscribe(session: AsyncSession, user: User, ward_id: uuid.UUID) -> None:
    if not await WardSubscriptionRepository(session).remove(user.id, ward_id):
        raise ResourceNotFoundError("Subscription", ward_id)
    await session.commit()

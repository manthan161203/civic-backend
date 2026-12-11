"""Messages between admins: recipients, send, inbox, sent, unread count, and read one.

An admin writes up their chain (the admins of their taluka and district, and every super
admin) and down to every admin in their area. Before, the composer read the list of admins
below the caller, so a ward admin had nobody to write to and nobody could write upward,
while the send itself accepted any admin in the state. A reply always reaches the admin who
wrote. The type, urgency and related-resource fields take only their listed values, and the
receiver must be an active admin other than the sender.
"""

import uuid
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import ADMIN_ROLES, UserRole
from app.core.exceptions import AuthorizationError, ResourceNotFoundError, ValidationError
from app.core.logger import get_logger
from app.core.pagination import PageParams, build_page
from app.models.admin_message_model import AdminMessage
from app.models.location_model import Taluka
from app.models.user_model import User
from app.repositories.admin_message_repository import (
    ADMIN_ROLES_TOP_DOWN,
    AdminMessageRepository,
)
from app.repositories.location_repository import WardRepository
from app.repositories.user_repository import UserRepository
from app.schemas.admin_message_schemas import (
    PREVIEW_LENGTH,
    AdminMessageResponse,
    AdminMessageSendRequest,
    MessagePerson,
    MessageRecipientResponse,
    RelatedResource,
)
from app.schemas.api_response_schemas import PageResponse

logger = get_logger(__name__)


def _person(user_id: uuid.UUID, user: User | None) -> MessagePerson:
    return MessagePerson(
        id=user_id, name=user.name if user else None, role=user.role if user else None
    )


def to_message_response(message: AdminMessage) -> AdminMessageResponse:
    body = message.body
    return AdminMessageResponse(
        id=message.id,
        sender=_person(message.sender_id, message.sender),
        receiver=_person(message.receiver_id, message.receiver),
        subject=message.subject,
        body=body,
        preview=body if len(body) <= PREVIEW_LENGTH else f"{body[:PREVIEW_LENGTH]}...",
        message_type=message.message_type,
        is_urgent=message.is_urgent,
        is_read=message.is_read is not None,
        created_at=message.created_at,
        related_resource=(
            RelatedResource(type=message.related_resource_type, id=message.related_resource_id)
            if message.related_resource_type
            else None
        ),
    )


async def _places_above(
    session: AsyncSession, admin: User
) -> tuple[Optional[uuid.UUID], Optional[uuid.UUID]]:
    """The taluka and district over the admin's own place, read from the ward or taluka when
    the admin's row does not record them."""
    if admin.role == UserRole.WARD_ADMIN and admin.ward_id is not None:
        place = await WardRepository(session).find_place_ids(admin.ward_id)
        if place is not None:
            return place
    if admin.role == UserRole.TALUKA_ADMIN and admin.taluka_id is not None:
        if admin.district_id is not None:
            return admin.taluka_id, admin.district_id
        taluka = await session.get(Taluka, admin.taluka_id)
        return admin.taluka_id, taluka.district_id if taluka else None
    if admin.role == UserRole.ADMIN:
        return None, None
    return admin.taluka_id, admin.district_id


async def list_recipients(session: AsyncSession, admin: User) -> list[MessageRecipientResponse]:
    """The admins the caller may write to, super admins first, then down the hierarchy."""
    taluka_id, district_id = await _places_above(session, admin)
    rows = await AdminMessageRepository(session).list_recipients(
        admin, taluka_id=taluka_id, district_id=district_id
    )
    recipients = []
    for recipient, ward_name, taluka_name, district_name in rows:
        place_names = {
            UserRole.WARD_ADMIN: ward_name,
            UserRole.TALUKA_ADMIN: taluka_name,
            UserRole.DISTRICT_ADMIN: district_name,
        }
        recipients.append(
            MessageRecipientResponse(
                id=recipient.id,
                name=recipient.name,
                role=recipient.role,
                place_name=place_names.get(UserRole(recipient.role)),
            )
        )
    # Stable: within a role the repository's order by name stays.
    return sorted(
        recipients, key=lambda recipient: ADMIN_ROLES_TOP_DOWN.index(UserRole(recipient.role))
    )


async def send_message(
    session: AsyncSession, sender: User, request: AdminMessageSendRequest
) -> AdminMessageResponse:
    if request.receiver_id == sender.id:
        raise ValidationError("receiver_id", "Cannot send a message to yourself")
    receiver = await UserRepository(session).find_active_by_id(request.receiver_id)
    if receiver is None or receiver.role not in ADMIN_ROLES:
        raise ResourceNotFoundError("Admin", request.receiver_id)
    taluka_id, district_id = await _places_above(session, sender)
    if not await AdminMessageRepository(session).may_write_to(
        sender, receiver.id, taluka_id=taluka_id, district_id=district_id
    ):
        raise AuthorizationError("message", "an admin outside your chain or area")
    message = AdminMessage(
        sender_id=sender.id,
        receiver_id=receiver.id,
        subject=request.subject,
        body=request.body,
        message_type=request.message_type,
        is_urgent=request.is_urgent,
        related_resource_type=request.related_resource_type,
        related_resource_id=request.related_resource_id,
    )
    session.add(message)
    await session.flush()
    loaded = await AdminMessageRepository(session).find_with_people(message.id)
    if loaded is None:
        raise ResourceNotFoundError("Message", message.id)
    response = to_message_response(loaded)
    await session.commit()
    logger.info("Admin %s sent message %s to %s", sender.id, message.id, receiver.id)
    return response


async def list_inbox(
    session: AsyncSession, admin: User, page: PageParams, *, unread_only: bool = False
) -> PageResponse[AdminMessageResponse]:
    repository = AdminMessageRepository(session)
    messages, total = await repository.list_page(
        repository.select_inbox(admin.id, unread_only=unread_only),
        offset=page.offset,
        limit=page.size,
    )
    return build_page([to_message_response(message) for message in messages], total, page)


async def list_sent(
    session: AsyncSession, admin: User, page: PageParams
) -> PageResponse[AdminMessageResponse]:
    repository = AdminMessageRepository(session)
    messages, total = await repository.list_page(
        repository.select_sent(admin.id), offset=page.offset, limit=page.size
    )
    return build_page([to_message_response(message) for message in messages], total, page)


async def count_unread(session: AsyncSession, admin: User) -> int:
    return await AdminMessageRepository(session).count_unread(admin.id)


async def read_message(
    session: AsyncSession, admin: User, message_id: uuid.UUID
) -> AdminMessageResponse:
    """The message, if the admin sent or received it; opening it as the receiver marks it read."""
    repository = AdminMessageRepository(session)
    message = await repository.find_with_people(message_id)
    if message is None or admin.id not in (message.sender_id, message.receiver_id):
        raise ResourceNotFoundError("Message", message_id)
    if message.receiver_id == admin.id and message.is_read is None:
        await repository.mark_read(message_id, admin.id)
        await session.commit()
        message = await repository.find_with_people(message_id)
        if message is None:
            raise ResourceNotFoundError("Message", message_id)
    return to_message_response(message)

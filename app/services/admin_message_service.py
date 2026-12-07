"""Messages between admins: send, inbox, sent, unread count, and read one.

Messaging is not limited to an area; admins across the hierarchy coordinate through it. The
type, urgency and related-resource fields take only their listed values (they were free text),
and the receiver must be an active admin other than the sender.
"""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import ADMIN_ROLES
from app.core.exceptions import ResourceNotFoundError, ValidationError
from app.core.logger import get_logger
from app.core.pagination import PageParams, build_page
from app.models.admin_message_model import AdminMessage
from app.models.user_model import User
from app.repositories.admin_message_repository import AdminMessageRepository
from app.repositories.user_repository import UserRepository
from app.schemas.admin_message_schemas import (
    PREVIEW_LENGTH,
    AdminMessageResponse,
    AdminMessageSendRequest,
    MessagePerson,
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


async def send_message(
    session: AsyncSession, sender: User, request: AdminMessageSendRequest
) -> AdminMessageResponse:
    if request.receiver_id == sender.id:
        raise ValidationError("receiver_id", "Cannot send a message to yourself")
    receiver = await UserRepository(session).find_active_by_id(request.receiver_id)
    if receiver is None or receiver.role not in ADMIN_ROLES:
        raise ResourceNotFoundError("Admin", request.receiver_id)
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

"""``/api/v1/admin/messages``: messages between admins. Static paths before ``/{message_id}``."""

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import ADMIN_ROLES
from app.core.database import get_async_session
from app.core.deps import require_role_async
from app.core.pagination import PageParams, get_page_params
from app.models.user_model import User
from app.schemas.admin_message_schemas import (
    AdminMessageResponse,
    AdminMessageSendRequest,
    MessageRecipientResponse,
    UnreadCountResponse,
)
from app.schemas.api_response_schemas import ApiResponse, PageResponse
from app.services import admin_message_service

router = APIRouter(prefix="/admin/messages", tags=["Admin: messages"])

require_admin = require_role_async(*ADMIN_ROLES)

ADMIN_ONLY: dict[int | str, dict[str, Any]] = {
    401: {"description": "Not signed in"},
    403: {"description": "Not an admin"},
}


@router.post(
    "",
    response_model=ApiResponse[AdminMessageResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Send a message to another admin",
    responses={
        **ADMIN_ONLY,
        403: {
            "description": (
                "Not an admin, or the receiver is outside your chain and area "
                "(see GET /admin/messages/recipients)"
            )
        },
        404: {"description": "No such active admin"},
        422: {"description": "Yourself, or a type, urgency or resource outside the listed values"},
    },
)
async def send_message(
    body: AdminMessageSendRequest,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[AdminMessageResponse]:
    return ApiResponse(data=await admin_message_service.send_message(session, admin, body))


@router.get(
    "/recipients",
    response_model=ApiResponse[list[MessageRecipientResponse]],
    summary=(
        "Admins you may write to: your taluka and district admins, the super admins, "
        "and every admin below you in your area"
    ),
    responses=ADMIN_ONLY,
)
async def list_recipients(
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[list[MessageRecipientResponse]]:
    return ApiResponse(data=await admin_message_service.list_recipients(session, admin))


@router.get(
    "/inbox",
    response_model=ApiResponse[PageResponse[AdminMessageResponse]],
    summary="Messages you received, newest first",
    responses=ADMIN_ONLY,
)
async def list_inbox(
    unread_only: bool = Query(False),
    page: PageParams = Depends(get_page_params),
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[PageResponse[AdminMessageResponse]]:
    return ApiResponse(
        data=await admin_message_service.list_inbox(session, admin, page, unread_only=unread_only)
    )


@router.get(
    "/sent",
    response_model=ApiResponse[PageResponse[AdminMessageResponse]],
    summary="Messages you sent, newest first",
    responses=ADMIN_ONLY,
)
async def list_sent(
    page: PageParams = Depends(get_page_params),
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[PageResponse[AdminMessageResponse]]:
    return ApiResponse(data=await admin_message_service.list_sent(session, admin, page))


@router.get(
    "/unread-count",
    response_model=ApiResponse[UnreadCountResponse],
    summary="How many received messages are unread",
    responses=ADMIN_ONLY,
)
async def count_unread(
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[UnreadCountResponse]:
    unread = await admin_message_service.count_unread(session, admin)
    return ApiResponse(data=UnreadCountResponse(unread_count=unread))


@router.get(
    "/{message_id}",
    response_model=ApiResponse[AdminMessageResponse],
    summary="A message you sent or received; opening a received one marks it read",
    responses={**ADMIN_ONLY, 404: {"description": "No such message of yours"}},
)
async def read_message(
    message_id: uuid.UUID,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[AdminMessageResponse]:
    return ApiResponse(data=await admin_message_service.read_message(session, admin, message_id))

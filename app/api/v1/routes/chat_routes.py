"""``/api/v1/chat``: one turn with the civic assistant."""

from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_async_session
from app.core.deps import get_current_user_async
from app.core.exceptions import ServiceUnavailableError
from app.core.rate_limit import limiter
from app.models.user_model import User
from app.schemas.api_response_schemas import ApiResponse
from app.schemas.chat_schemas import ChatRequest, ChatResponse
from app.services import chat_service

router = APIRouter(prefix="/chat", tags=["Chat"])

# The daily allowance's key in the shared rate-limit storage.
CHAT_RATE_LIMIT_SCOPE = "ai-chat"

CHAT_ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"description": "Not signed in"},
    422: {"description": "The message is empty or too long"},
    429: {"description": "Today's chat turns are used up"},
}


def chat_turn_limit() -> str:
    """Chat turns per user per day, read on each request so a settings change applies at once."""
    return f"{settings.AI_CHAT_TURNS_PER_USER_PER_DAY}/day"


@router.post(
    "",
    response_model=ApiResponse[ChatResponse],
    summary="Ask the civic assistant; it may look up the signed-in user's own data",
    responses={**CHAT_ERRORS, 503: {"description": "The assistant is unavailable or busy"}},
)
@limiter.shared_limit(chat_turn_limit, scope=CHAT_RATE_LIMIT_SCOPE)
async def send_chat_message(
    request: Request,
    body: ChatRequest,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[ChatResponse]:
    reply = await chat_service.answer_message(session, current_user, body.message, body.issue_id)
    if reply is None:
        raise ServiceUnavailableError(chat_service.UNAVAILABLE_REPLY)
    return ApiResponse(data=ChatResponse(reply=reply))

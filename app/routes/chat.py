"""Legacy ``POST /chat``: a thin adapter over :mod:`app.services.chat_service`.

It stays until the mobile app moves to ``POST /api/v1/chat`` (roadmap P6). It keeps the old
``{"reply": ...}`` shape and, when the assistant is unavailable, answers 200 with a fixed
reply, as it always has. Both paths share one daily allowance per user.
"""

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.routes.chat_routes import CHAT_ERRORS, CHAT_RATE_LIMIT_SCOPE, chat_turn_limit
from app.core.database import get_async_session
from app.core.deps import get_current_user_async
from app.core.rate_limit import limiter
from app.models.user_model import User
from app.schemas.chat_schemas import ChatRequest, ChatResponse
from app.services import chat_service

router = APIRouter(prefix="/chat", tags=["Chat"])


@router.post(
    "",
    response_model=ChatResponse,
    summary="Legacy: use POST /api/v1/chat",
    responses=CHAT_ERRORS,
)
@limiter.shared_limit(chat_turn_limit, scope=CHAT_RATE_LIMIT_SCOPE)
async def civic_chat(
    request: Request,
    body: ChatRequest,
    current_user: User = Depends(get_current_user_async),
    session: AsyncSession = Depends(get_async_session),
) -> ChatResponse:
    reply = await chat_service.answer_message(session, current_user, body.message, body.issue_id)
    return ChatResponse(reply=reply or chat_service.UNAVAILABLE_REPLY)

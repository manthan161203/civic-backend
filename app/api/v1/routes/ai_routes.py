"""``/api/v1/ai``: AI helpers for the signed-in user."""

from typing import Any, Optional

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile

from app.constants.enums import Language
from app.core.config import settings
from app.core.deps import get_current_user_async
from app.core.rate_limit import limiter
from app.models.user_model import User
from app.schemas.ai_schemas import TranscriptionResponse
from app.schemas.api_response_schemas import ApiResponse
from app.services import transcription_service

router = APIRouter(prefix="/ai", tags=["AI"])

# The legacy POST /issues/transcribe counts against the same daily allowance.
TRANSCRIPTION_RATE_LIMIT_SCOPE = "ai-transcription"

TRANSCRIPTION_ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"description": "Not signed in"},
    413: {"description": "The audio is larger than the request size limit"},
    422: {"description": "The language is not en, hi or gu, or the file is not accepted audio"},
    429: {"description": "Today's transcriptions are used up"},
    503: {"description": "Transcription is unavailable"},
}


def transcription_limit() -> str:
    """Transcriptions per user per day, read on each request so a change applies at once."""
    return f"{settings.AI_TRANSCRIPTIONS_PER_USER_PER_DAY}/day"


@router.post(
    "/transcriptions",
    response_model=ApiResponse[TranscriptionResponse],
    summary="Turn a voice note into text for an issue description",
    responses=TRANSCRIPTION_ERRORS,
)
@limiter.shared_limit(transcription_limit, scope=TRANSCRIPTION_RATE_LIMIT_SCOPE)
async def create_transcription(
    request: Request,
    audio: UploadFile = File(
        ..., description="The voice note: WAV, MP3, M4A, AAC, OGG, FLAC or WebM"
    ),
    language: Optional[Language] = Form(
        None, description="The language spoken; the user's own language when left out"
    ),
    current_user: User = Depends(get_current_user_async),
) -> ApiResponse[TranscriptionResponse]:
    spoken_language = language or Language(current_user.language)
    text = await transcription_service.transcribe_audio(
        await audio.read(), spoken_language, user_id=current_user.id
    )
    return ApiResponse(data=TranscriptionResponse(text=text, language=spoken_language))

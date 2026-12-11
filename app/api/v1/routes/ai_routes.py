"""``/api/v1/ai``: AI helpers for the signed-in user."""

import uuid
from typing import Any, Optional

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.enums import ADMIN_ROLES, Language, UserRole
from app.core.config import settings
from app.core.database import end_read_transaction, get_async_session
from app.core.deps import get_current_user_async, require_role_async
from app.core.rate_limit import limiter
from app.models.user_model import User
from app.schemas.ai_schemas import (
    IssueTranslationResponse,
    ReportAssistResponse,
    TranscriptionResponse,
)
from app.schemas.api_response_schemas import ApiResponse
from app.services import report_assist_service, transcription_service, translation_service

router = APIRouter(prefix="/ai", tags=["AI"])

# The daily allowances' keys in the shared rate-limit storage.
TRANSCRIPTION_RATE_LIMIT_SCOPE = "ai-transcription"
REPORT_ASSIST_RATE_LIMIT_SCOPE = "ai-report-assist"
REPORT_TEXT_MAX_LENGTH = 2000

# The people who may file a report (POST /api/v1/issues) may ask for a draft of one.
require_reporter = require_role_async(UserRole.CITIZEN, UserRole.ADMIN)
# Translation serves the people who act on issues.
require_staff = require_role_async(UserRole.WORKER, *ADMIN_ROLES)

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
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[TranscriptionResponse]:
    spoken_language = language or Language(current_user.language)
    # The sign-in check's read must not sit open while the model works.
    await end_read_transaction(session)
    text = await transcription_service.transcribe_audio(
        await audio.read(), spoken_language, user_id=current_user.id
    )
    return ApiResponse(data=TranscriptionResponse(text=text, language=spoken_language))


def report_assist_limit() -> str:
    """Draft reports per user per day, read on each request so a change applies at once."""
    return f"{settings.AI_REPORT_ASSISTS_PER_USER_PER_DAY}/day"


@router.post(
    "/report-assist",
    response_model=ApiResponse[ReportAssistResponse],
    summary="Draft a report from a photo, a voice note or text; nothing is filed",
    responses={
        401: {"description": "Not signed in"},
        403: {"description": "Not a citizen or the super admin"},
        413: {"description": "The upload is larger than the request size limit"},
        422: {"description": "Nothing to draft from, or a photo or audio that is not accepted"},
        429: {"description": "Today's drafts are used up"},
    },
)
@limiter.shared_limit(report_assist_limit, scope=REPORT_ASSIST_RATE_LIMIT_SCOPE)
async def create_report_draft(
    request: Request,
    photo: Optional[UploadFile] = File(None, description="A photo of the problem"),
    audio: Optional[UploadFile] = File(None, description="A voice note describing it"),
    text: Optional[str] = Form(None, max_length=REPORT_TEXT_MAX_LENGTH),
    language: Optional[Language] = Form(
        None, description="The language to write the draft in; the user's own when left out"
    ),
    current_user: User = Depends(require_reporter),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[ReportAssistResponse]:
    # The sign-in check's read must not sit open while the model works.
    await end_read_transaction(session)
    draft = await report_assist_service.suggest_report(
        user_id=current_user.id,
        language=language or Language(current_user.language),
        text=text,
        photo_bytes=await photo.read() if photo else None,
        audio_bytes=await audio.read() if audio else None,
    )
    message = "" if draft.is_available else "Suggestions are unavailable; please fill in the form."
    return ApiResponse(data=draft, message=message)


@router.get(
    "/issues/{issue_id}/translation",
    response_model=ApiResponse[IssueTranslationResponse],
    summary="The issue's description and comments translated; the originals are unchanged",
    responses={
        401: {"description": "Not signed in"},
        403: {"description": "Not a worker or admin, or a worker not assigned to the issue"},
        404: {"description": "No such issue that you can read"},
        422: {"description": "The language is not en, hi or gu"},
    },
)
async def get_issue_translation(
    issue_id: uuid.UUID,
    language: Optional[Language] = Query(
        None, description="The language to translate into; the user's own when left out"
    ),
    current_user: User = Depends(require_staff),
    session: AsyncSession = Depends(get_async_session),
) -> ApiResponse[IssueTranslationResponse]:
    translation = await translation_service.translate_issue(
        session, issue_id, current_user, language or Language(current_user.language)
    )
    message = "" if translation.is_available else "Translation is unavailable right now."
    return ApiResponse(data=translation, message=message)

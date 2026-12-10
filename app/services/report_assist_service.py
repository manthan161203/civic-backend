"""Report assist: a photo, a voice note or a few words become a draft report.

- Nothing is filed. The app fills its report form with the draft; the citizen edits it and
  files it through the normal report route, with its checks.
- The draft is written in the citizen's language (en, hi or gu) whatever they spoke or typed.
- Phone, Aadhaar and email numbers are taken out of the words before any model sees them.
- Off (``AI_REPORT_ASSIST_ENABLED``), without a key, over budget or on any failure, the answer
  says "unavailable" and the citizen fills the form by hand; a transcript already made is
  still returned.
"""

import uuid
from typing import Any, Optional

from app.constants.ai import AiFeature
from app.constants.enums import Language
from app.core.config import settings
from app.constants.uploads import MAX_PHOTO_SIZE_BYTES
from app.core.exceptions import ServiceUnavailableError, ValidationError
from app.core.logger import get_logger
from app.integrations.ai.gemini_client import generate_structured
from app.integrations.ai.prompts import build_report_assist_prompt
from app.schemas.ai_schemas import ReportAssistResponse, ReportSuggestion
from app.services.issue_ai_service import image_part
from app.integrations.storage.storage_client import detect_image_type
from app.services.transcription_service import transcribe_audio
from app.utils.pii_redaction import redact_personal_numbers

logger = get_logger(__name__)

REPORT_TEXT_MAX_LENGTH = 2000


def _checked_photo(photo_bytes: Optional[bytes]) -> Optional[tuple[bytes, str]]:
    if not photo_bytes:
        return None
    mime_type = detect_image_type(photo_bytes)
    if mime_type is None:
        raise ValidationError("photo", "is not a JPEG, PNG, GIF or WebP image")
    if len(photo_bytes) > MAX_PHOTO_SIZE_BYTES:
        raise ValidationError(
            "photo", f"must be at most {MAX_PHOTO_SIZE_BYTES // (1024 * 1024)} MB"
        )
    return photo_bytes, mime_type


async def suggest_report(
    *,
    user_id: uuid.UUID,
    language: Language,
    text: Optional[str] = None,
    photo_bytes: Optional[bytes] = None,
    audio_bytes: Optional[bytes] = None,
) -> ReportAssistResponse:
    """A draft from whatever the citizen gave; at least one of text, photo or audio.

    Raises:
        ValidationError: 422, with nothing to draft from, or a photo or audio that is not
            accepted.
    """
    words = (text or "").strip()
    if not words and not photo_bytes and not audio_bytes:
        raise ValidationError("report", "send a photo, a voice note or some text")
    photo = _checked_photo(photo_bytes)
    unavailable = ReportAssistResponse(is_available=False, language=language)
    if not settings.AI_REPORT_ASSIST_ENABLED:
        return unavailable

    transcript: Optional[str] = None
    if audio_bytes:
        try:
            transcript = await transcribe_audio(audio_bytes, language, user_id=user_id)
        except ServiceUnavailableError:
            return unavailable
    citizen_words = "\n".join(part for part in (words, transcript) if part)
    citizen_words = redact_personal_numbers(citizen_words)[:REPORT_TEXT_MAX_LENGTH]
    if not citizen_words and photo is None:
        # The voice note held no speech and there is no photo: nothing to draft from.
        return ReportAssistResponse(is_available=True, transcript=transcript, language=language)

    contents: list[Any] = []
    if photo is not None:
        contents.append(image_part(*photo))
    contents.append(build_report_assist_prompt(language, citizen_words))
    suggestion = await generate_structured(
        AiFeature.REPORT_ASSIST,
        settings.GEMINI_FAST_MODEL,
        contents,
        ReportSuggestion,
        user_id=user_id,
    )
    if suggestion is None:
        return ReportAssistResponse(is_available=False, transcript=transcript, language=language)
    return ReportAssistResponse(
        is_available=True, suggestion=suggestion, transcript=transcript, language=language
    )

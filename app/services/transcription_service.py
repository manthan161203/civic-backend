"""Voice notes to text, on Gemini's transcription model.

The audio's format comes from its bytes (:func:`app.utils.audio_type.detect_audio_type`),
never from its name or declared type. The language is a hint, one of English, Hindi or
Gujarati; the transcript comes back in that language's own script. Nothing is stored: the
text goes back to the person who spoke it, to put in a description they can still edit.
"""

import uuid
from typing import Optional

from google.genai import types

from app.constants.ai import AiFeature
from app.constants.enums import Language
from app.core.config import settings
from app.core.exceptions import ServiceUnavailableError, ValidationError
from app.integrations.ai import gemini_client
from app.integrations.ai.prompts import build_transcription_prompt
from app.utils.audio_type import detect_audio_type

# Shorter than this cannot hold a spoken word in any accepted format.
MIN_AUDIO_BYTES = 1000
# Gemini takes inline audio up to 20 MB; the request body cap is lower today.
MAX_INLINE_AUDIO_BYTES = 20 * 1024 * 1024
ACCEPTED_FORMATS = "WAV, MP3, M4A, AAC, OGG, FLAC or WebM"
UNAVAILABLE_MESSAGE = "Voice typing is unavailable right now. Please type the description."


async def transcribe_audio(
    audio_bytes: bytes, language: Language, *, user_id: Optional[uuid.UUID] = None
) -> str:
    """The words spoken in ``audio_bytes``; empty when there is no speech.

    Raises:
        ValidationError: 422, when the bytes are not accepted audio or are too short or long.
        ServiceUnavailableError: 503, without a key, over budget, or when Gemini fails.
    """
    mime_type = detect_audio_type(audio_bytes)
    if mime_type is None:
        raise ValidationError("audio", f"is not {ACCEPTED_FORMATS} audio")
    if len(audio_bytes) < MIN_AUDIO_BYTES:
        raise ValidationError("audio", "is too short to hold speech")
    if len(audio_bytes) > MAX_INLINE_AUDIO_BYTES:
        raise ValidationError(
            "audio", f"must be at most {MAX_INLINE_AUDIO_BYTES // (1024 * 1024)} MB"
        )

    response = await gemini_client.generate(
        AiFeature.TRANSCRIBE,
        settings.GEMINI_TRANSCRIBE_MODEL,
        [
            types.Part.from_bytes(data=audio_bytes, mime_type=mime_type),
            build_transcription_prompt(language),
        ],
        types.GenerateContentConfig(max_output_tokens=settings.AI_MAX_TOKENS),
        user_id=user_id,
    )
    if response is None:
        raise ServiceUnavailableError(UNAVAILABLE_MESSAGE)
    return (response.text or "").strip()

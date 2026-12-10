"""What Gemini sees in issue photos: the type and severity of a before-photo, and whether an
after-photo shows the problem fixed.

Both answers are hints. Nothing is decided by them: a classification fills the ``ai_*``
fields an admin can read, and a verification is shown next to the resolution. Without a
key, over budget, or on any failure, they return the empty answer and the caller goes on.
"""

import uuid
from typing import Any, Optional

from google.genai import types

from app.constants.ai import AiFeature
from app.core.config import settings
from app.core.logger import get_logger
from app.integrations.ai.gemini_client import generate_structured
from app.integrations.ai.prompts import (
    CLASSIFY_ISSUE_PROMPT,
    COMPARE_RESOLUTION_PROMPT,
    VERIFY_RESOLUTION_PROMPT,
)
from app.integrations.storage.storage_client import detect_image_type
from app.schemas.ai_schemas import (
    IssueClassification,
    ResolutionComparison,
    ResolutionVerification,
)

logger = get_logger("ai")

EMPTY_CLASSIFICATION: dict[str, Any] = {
    "issue_type": None,
    "severity": None,
    "confidence": None,
    "tags": [],
    "suggested_description": None,
}
EMPTY_VERIFICATION: dict[str, Any] = {
    "is_resolved": None,
    "confidence": None,
    "resolution_quality": None,
    "notes": None,
}
DEFAULT_IMAGE_MIME_TYPE = "image/jpeg"
NOT_SAME_PLACE_NOTE = "The after photo does not show the reported place."
NOTES_MAX_LENGTH = 200


def image_part(image_bytes: bytes, mime_type: str) -> types.Part:
    """An image for a Gemini request; anything not an image type is sent as JPEG."""
    if not mime_type.startswith("image/"):
        mime_type = DEFAULT_IMAGE_MIME_TYPE
    return types.Part.from_bytes(data=image_bytes, mime_type=mime_type)


async def classify_issue(
    image_bytes: bytes,
    mime_type: str = DEFAULT_IMAGE_MIME_TYPE,
    *,
    user_id: Optional[uuid.UUID] = None,
) -> dict:
    """The issue type, severity, tags and a short description a before-photo suggests."""
    classification = await generate_structured(
        AiFeature.CLASSIFY_PHOTO,
        settings.GEMINI_FAST_MODEL,
        [image_part(image_bytes, mime_type), CLASSIFY_ISSUE_PROMPT],
        IssueClassification,
        user_id=user_id,
    )
    if classification is None:
        return dict(EMPTY_CLASSIFICATION)
    return classification.model_dump(mode="json")


async def verify_resolution(
    image_bytes: bytes,
    mime_type: str = DEFAULT_IMAGE_MIME_TYPE,
    *,
    user_id: Optional[uuid.UUID] = None,
) -> dict:
    """Whether an after-photo shows the problem fixed, how well, and a short note."""
    verification = await generate_structured(
        AiFeature.VERIFY_RESOLUTION,
        settings.GEMINI_FAST_MODEL,
        [image_part(image_bytes, mime_type), VERIFY_RESOLUTION_PROMPT],
        ResolutionVerification,
        user_id=user_id,
    )
    if verification is None:
        return dict(EMPTY_VERIFICATION)
    return verification.model_dump(mode="json")


async def compare_resolution(
    before_bytes: bytes,
    after_bytes: bytes,
    after_mime_type: str = DEFAULT_IMAGE_MIME_TYPE,
    *,
    user_id: Optional[uuid.UUID] = None,
) -> Optional[dict]:
    """Whether the after-photo shows the before-photo's problem fixed, at the same place.

    The same keys as :func:`verify_resolution`. An after-photo of somewhere else counts as
    not resolved and poor, so it reaches admin review; the resolution itself stands. None
    when AI is unavailable or fails, so the caller can fall back to the after-photo alone.
    """
    comparison = await generate_structured(
        AiFeature.COMPARE_RESOLUTION,
        settings.GEMINI_SMART_MODEL,
        [
            image_part(before_bytes, detect_image_type(before_bytes) or DEFAULT_IMAGE_MIME_TYPE),
            image_part(after_bytes, after_mime_type),
            COMPARE_RESOLUTION_PROMPT,
        ],
        ResolutionComparison,
        user_id=user_id,
    )
    if comparison is None:
        return None
    if not comparison.is_same_place:
        return {
            "is_resolved": False,
            "confidence": comparison.confidence,
            "resolution_quality": "poor",
            "notes": f"{NOT_SAME_PLACE_NOTE} {comparison.notes or ''}".strip()[:NOTES_MAX_LENGTH],
        }
    return {
        "is_resolved": comparison.is_resolved,
        "confidence": comparison.confidence,
        "resolution_quality": comparison.resolution_quality,
        "notes": comparison.notes,
    }

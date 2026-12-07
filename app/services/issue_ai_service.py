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
from app.integrations.ai.prompts import CLASSIFY_ISSUE_PROMPT, VERIFY_RESOLUTION_PROMPT
from app.schemas.ai_schemas import IssueClassification, ResolutionVerification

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

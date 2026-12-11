"""Translation of an issue's description and comments for the workers and admins who read it.

- The originals are never changed: the translation is a separate answer, cached by content
  for a week, so the same text in the same language is translated once.
- A worker or admin sees exactly the comments they could read anyway (internal ones
  included for staff), and only on an issue they may read.
- Phone, Aadhaar and email numbers are taken out before the model sees the words; the
  original, with them, is still served by the issue and comment routes.
- Off (``AI_TRANSLATION_ENABLED``), without a key, over budget or on failure, the answer says
  "unavailable"; nothing fails.
"""

import hashlib
import json
import uuid
from typing import Any, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.ai import AiFeature
from app.constants.enums import Language
from app.core.config import settings
from app.core.database import end_read_transaction
from app.integrations.ai.gemini_client import generate_structured
from app.integrations.ai.prompts import build_translation_prompt
from app.integrations.cache.redis_client import get_or_compute
from app.models.user_model import User
from app.repositories.comment_repository import CommentRepository
from app.schemas.ai_schemas import IssueTranslationResponse, TranslatedComment, TranslationBatch
from app.services.issue_access_service import can_read_internal_comments
from app.services.issue_query_service import get_readable_issue
from app.utils.pii_redaction import redact_personal_numbers

TRANSLATION_CACHE_SECONDS = 7 * 24 * 3600
MAX_COMMENTS_TRANSLATED = 50
DESCRIPTION_KEY = "description"
COMMENT_KEY_PREFIX = "comment:"


async def _translate(
    texts: dict[str, str], language: Language, user_id: uuid.UUID
) -> Optional[dict[str, str]]:
    """key -> translated text, or None when the model could not answer."""
    batch = await generate_structured(
        AiFeature.TRANSLATE,
        settings.GEMINI_FAST_MODEL,
        [
            build_translation_prompt(language),
            json.dumps(
                [{"key": key, "text": text} for key, text in texts.items()], ensure_ascii=False
            ),
        ],
        TranslationBatch,
        user_id=user_id,
    )
    if batch is None:
        return None
    return {item.key: item.text for item in batch.items if item.key in texts}


async def translate_issue(
    session: AsyncSession, issue_id: uuid.UUID, user: User, language: Language
) -> IssueTranslationResponse:
    issue = await get_readable_issue(session, issue_id, user)
    comments = await CommentRepository(session).list_for_issue(
        issue_id,
        include_internal=can_read_internal_comments(user),
        limit=MAX_COMMENTS_TRANSLATED,
    )
    texts: dict[str, str] = {}
    if issue.description and issue.description.strip():
        texts[DESCRIPTION_KEY] = redact_personal_numbers(issue.description)
    for comment in comments:
        body = str(comment.body or "")
        if body.strip():
            texts[f"{COMMENT_KEY_PREFIX}{comment.id}"] = redact_personal_numbers(body)
    if not texts:
        return IssueTranslationResponse(language=language, is_available=True)
    if not settings.AI_TRANSLATION_ENABLED:
        return IssueTranslationResponse(language=language, is_available=False)

    fingerprint = hashlib.sha256(
        json.dumps([language, sorted(texts.items())], ensure_ascii=False).encode()
    ).hexdigest()
    user_id = user.id
    # The model may take longer than Postgres lets a transaction sit idle.
    await end_read_transaction(session)

    async def compute() -> Optional[dict[str, Any]]:
        return await _translate(texts, language, user_id)

    translated: Optional[dict[str, str]] = await get_or_compute(
        f"translation:{fingerprint}", TRANSLATION_CACHE_SECONDS, compute
    )
    if translated is None:
        return IssueTranslationResponse(language=language, is_available=False)
    return IssueTranslationResponse(
        language=language,
        is_available=True,
        description=translated.get(DESCRIPTION_KEY),
        comments=[
            TranslatedComment(comment_id=uuid.UUID(key[len(COMMENT_KEY_PREFIX) :]), body=text)
            for key, text in translated.items()
            if key.startswith(COMMENT_KEY_PREFIX)
        ],
    )

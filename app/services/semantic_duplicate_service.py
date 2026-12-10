"""Duplicates by meaning: a new report that describes the same problem as one nearby.

Today's rule marks a report a duplicate when one of the same type was filed within 50 m in the
last 48 h. Two citizens often pick different types for one problem ("drain" and "water" for a
burst pipe), so the description is embedded too (``GEMINI_EMBEDDING_MODEL``) and compared with
the embedded originals of any type in that radius and window. At or above
``SEMANTIC_DUPLICATE_SIMILARITY`` the report is marked a duplicate of the closest, exactly as
the type rule does. Off (``AI_SEMANTIC_DUPLICATES_ENABLED``), without a key or on failure,
nothing changes: the report stands as filed.
"""

import uuid
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.ai import SEMANTIC_DUPLICATE_SIMILARITY, AiFeature
from app.core.config import settings
from app.core.logger import get_logger
from app.integrations.ai.gemini_client import embed
from app.repositories.issue_repository import IssueRepository
from app.utils.pii_redaction import redact_personal_numbers
from app.utils.vector_math import cosine_similarity

logger = get_logger(__name__)

DUPLICATE_WINDOW = timedelta(hours=48)
EMBEDDED_TEXT_MAX_LENGTH = 2000


async def find_duplicate_by_meaning(
    session: AsyncSession,
    issue_id: uuid.UUID,
    description: Optional[str],
    latitude: float,
    longitude: float,
    *,
    reported_at: datetime,
    user_id: uuid.UUID,
) -> Optional[uuid.UUID]:
    """Store the new issue's embedding and return the original it repeats, if any.

    The caller marks the duplicate; this only reads candidates and saves the embedding.
    """
    words = (description or "").strip()
    if not settings.AI_SEMANTIC_DUPLICATES_ENABLED or not words:
        return None
    embedding = await embed(
        AiFeature.EMBED_ISSUE,
        settings.GEMINI_EMBEDDING_MODEL,
        redact_personal_numbers(words)[:EMBEDDED_TEXT_MAX_LENGTH],
        user_id=user_id,
    )
    if embedding is None:
        return None
    repository = IssueRepository(session)
    candidates = await repository.list_embedded_near(
        latitude, longitude, reported_at - DUPLICATE_WINDOW, excluding_id=issue_id
    )
    best_id, best_similarity = None, 0.0
    for candidate_id, candidate_embedding in candidates:
        similarity = cosine_similarity(embedding, candidate_embedding)
        if similarity > best_similarity:
            best_id, best_similarity = candidate_id, similarity
    issue = await repository.find_live_for_update(issue_id)
    if issue is None:
        return None
    issue.description_embedding = embedding
    await session.commit()
    if best_id is not None and best_similarity >= SEMANTIC_DUPLICATE_SIMILARITY:
        logger.info(
            "Issue %s repeats %s by meaning (similarity %.2f)", issue_id, best_id, best_similarity
        )
        return best_id
    return None

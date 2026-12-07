"""AI moderation of comments and issue descriptions, run by the jobs process.

- Every new comment and issue is read once (``moderated_at``). Public comments and
  descriptions go to the model; internal staff notes are only marked read.
- Text the model finds abusive, hateful, harassing, sexual, threatening or spam becomes a
  pending flag with ``source`` "ai" in the admins' moderation queue (GET
  /api/v1/admin/flags). Nothing is hidden or deleted: an admin decides.
- Phone, Aadhaar and email numbers are taken out before the model sees the text.
- Off (``AI_MODERATION_ENABLED``) or without a key, nothing is claimed. A text the model
  could not read (over budget, an error) is released for the next pass.
"""

from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.ai import AiFeature
from app.constants.enums import FlagReason
from app.core.config import settings
from app.core.logger import get_logger
from app.core.time import now_utc
from app.integrations.ai.gemini_client import generate_structured
from app.integrations.ai.prompts import MODERATION_PROMPT
from app.repositories.moderation_repository import ModerationRepository
from app.schemas.ai_schemas import ModerationVerdict
from app.utils.pii_redaction import redact_personal_numbers

logger = get_logger(__name__)

MODERATION_BATCH_SIZE = 10
MODERATED_TEXT_MAX_LENGTH = 4000
SPAM_CATEGORY = "spam"


async def _verdict(text: Optional[str]) -> Optional[ModerationVerdict]:
    """None when the model could not answer; acceptable at once for empty text."""
    words = (text or "").strip()
    if not words:
        return ModerationVerdict(is_acceptable=True, category="none")
    return await generate_structured(
        AiFeature.MODERATE,
        settings.GEMINI_FAST_MODEL,
        [MODERATION_PROMPT, redact_personal_numbers(words)[:MODERATED_TEXT_MAX_LENGTH]],
        ModerationVerdict,
    )


def _flag_fields(verdict: ModerationVerdict) -> dict[str, str]:
    reason = FlagReason.SPAM if verdict.category == SPAM_CATEGORY else FlagReason.INAPPROPRIATE
    details = f"AI moderation: {verdict.category}"
    if verdict.reason:
        details = f"{details}. {verdict.reason}"
    return {"reason": reason, "details": details}


def is_enabled() -> bool:
    return settings.AI_MODERATION_ENABLED and bool(settings.GEMINI_API_KEY)


async def run_moderation_pass(session: AsyncSession) -> int:
    """Read one batch of new comments and descriptions; the number of flags raised."""
    if not is_enabled():
        return 0
    repository = ModerationRepository(session)
    now = now_utc()
    comments = await repository.claim_comments(now, MODERATION_BATCH_SIZE)
    issues = await repository.claim_issues(now, MODERATION_BATCH_SIZE)
    # The claim is committed before any model call, so no transaction stays open meanwhile.
    await session.commit()

    flagged = 0
    for comment_id, issue_id, body, is_internal in comments:
        if is_internal:
            continue
        verdict = await _verdict(body)
        if verdict is None:
            await repository.release_comment(comment_id)
        elif not verdict.is_acceptable:
            await repository.add_ai_flag(
                issue_id=issue_id, comment_id=comment_id, **_flag_fields(verdict)
            )
            flagged += 1
        await session.commit()
    for issue_id, description in issues:
        verdict = await _verdict(description)
        if verdict is None:
            await repository.release_issue(issue_id)
        elif not verdict.is_acceptable:
            await repository.add_ai_flag(
                issue_id=issue_id, comment_id=None, **_flag_fields(verdict)
            )
            flagged += 1
        await session.commit()
    if flagged:
        logger.info("AI moderation flagged %d text(s) for review", flagged)
    return flagged

"""A short written summary of the admin insight numbers, from Gemini's smart model.

The numbers are computed in SQL and are complete without this; the summary is laid on top
of them. So it fails quietly: without a key, over budget or on any failure it returns None,
and the dashboard shows the numbers alone. Only aggregates are sent: no issue text, no
addresses and nothing that identifies a person, however the model behaves.
"""

import json
import uuid
from typing import Any, Optional

from google.genai import types

from app.constants.ai import AiFeature
from app.core.config import settings
from app.integrations.ai import gemini_client
from app.integrations.ai.prompts import EXPLAIN_SUGGESTIONS_PROMPT, INSIGHTS_SYSTEM_PROMPT

# Only this many notable movements and anomalies are described, so the model is not
# invited to narrate a category that went from 2 to 3.
MAX_ITEMS_DESCRIBED = 5


def build_insight_facts(payload: dict[str, Any]) -> dict[str, Any]:
    """The aggregates from a ``GET /admin/insights`` payload that the model may read."""
    return {
        "period_days": payload.get("period_days"),
        "ai_quality": payload.get("ai_quality"),
        "throughput": payload.get("throughput"),
        "notable_movement": [
            movement for movement in payload.get("movement", []) if movement.get("notable")
        ][:MAX_ITEMS_DESCRIBED],
        "anomalies": payload.get("anomalies", [])[:MAX_ITEMS_DESCRIBED],
    }


async def summarise_insights(
    payload: dict[str, Any], *, user_id: Optional[uuid.UUID] = None
) -> Optional[str]:
    """Two to four sentences about ``payload`` for the admin, or None when AI is unavailable."""
    response = await gemini_client.generate(
        AiFeature.INSIGHTS,
        settings.GEMINI_SMART_MODEL,
        [json.dumps(build_insight_facts(payload), default=str)],
        types.GenerateContentConfig(
            system_instruction=INSIGHTS_SYSTEM_PROMPT,
            max_output_tokens=settings.AI_MAX_TOKENS,
            # Thinking counts against the output cap. At the model's default level it used
            # all 1024 tokens and left no summary (checked live 2026-12-04); LOW used about
            # 300. MINIMAL is not supported by the smart model.
            thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW),
        ),
        user_id=user_id,
    )
    if response is None:
        return None
    return (response.text or "").strip() or None


async def explain_worker_suggestions(
    issue_facts: dict[str, Any],
    suggestions: list[dict[str, Any]],
    *,
    user_id: Optional[uuid.UUID] = None,
) -> Optional[str]:
    """A few sentences on why the workers rank as they do, or None when AI is unavailable.

    The workers are given as #1, #2 in list order, never by name.
    """
    response = await gemini_client.generate(
        AiFeature.EXPLAIN_SUGGESTIONS,
        settings.GEMINI_FAST_MODEL,
        [json.dumps({"issue": issue_facts, "ranked_workers": suggestions}, default=str)],
        types.GenerateContentConfig(
            system_instruction=EXPLAIN_SUGGESTIONS_PROMPT,
            max_output_tokens=settings.AI_MAX_TOKENS,
        ),
        user_id=user_id,
    )
    if response is None:
        return None
    return (response.text or "").strip() or None

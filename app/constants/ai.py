"""AI features, their price table and the limits every Gemini call runs under."""

from enum import StrEnum


class AiFeature(StrEnum):
    """What a model call was for; recorded with its cost in ``ai_usage_events``."""

    CLASSIFY_PHOTO = "classify_photo"
    VERIFY_RESOLUTION = "verify_resolution"
    CHAT = "chat"
    INSIGHTS = "insights"
    TRANSCRIBE = "transcribe"
    WARD_DIGEST = "ward_digest"
    SLA_RISK = "sla_risk"
    REPORT_ASSIST = "report_assist"
    COMPARE_RESOLUTION = "compare_resolution"
    MODERATE = "moderate"
    TRANSLATE = "translate"
    EMBED_ISSUE = "embed_issue"
    EXPLAIN_SUGGESTIONS = "explain_suggestions"


# US dollars per million tokens (input, output including thinking), from the Gemini API
# pricing page on 2026-12-04. A model missing here is charged at the most expensive row, so
# the budget errs on the safe side.
GEMINI_PRICES_PER_MILLION_TOKENS: dict[str, tuple[float, float]] = {
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-3.8-flash": (1.50, 7.50),
    "gemini-4-hydrogen": (1.50, 7.50),
    "gemini-3.5-transcribe": (2.00, 0.00),
    "gemini-embedding-2": (0.20, 0.00),
}
MOST_EXPENSIVE_PRICE_PER_MILLION_TOKENS = (2.00, 7.50)
# Embedding answers carry no token counts; the ledger estimates them from the text length.
CHARACTERS_PER_TOKEN_ESTIMATE = 4
# Two reports within 50 m and 48 h whose descriptions are at least this similar (cosine of
# their gemini-embedding-2 embeddings) describe the same problem.
SEMANTIC_DUPLICATE_SIMILARITY = 0.88

# Retried on these statuses (rate limit, server errors), with exponential backoff.
GEMINI_RETRY_STATUS_CODES = [429, 500, 503, 504]
GEMINI_RETRY_ATTEMPTS = 3
GEMINI_RETRY_INITIAL_DELAY_SECONDS = 1.0
GEMINI_RETRY_MAX_DELAY_SECONDS = 8.0

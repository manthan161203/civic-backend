"""The one Gemini client: async, time-limited, retried, structured, and on a budget.

Every call to Gemini goes through :func:`generate_structured` (an answer matching a
Pydantic schema) or :func:`generate` (the raw response, for text and function calling). Both

- use the async client (``client.aio``), so no thread pool is needed;
- give up after ``AI_REQUEST_TIMEOUT_SECONDS`` and retry 429 and 5xx answers with
  exponential backoff (``GEMINI_RETRY_*`` in ``app/constants/ai.py``);
- for a structured answer, ask for JSON matching a Pydantic schema and return the parsed
  object, so no one parses free text again;
- refuse to call the model once ``AI_MONTHLY_BUDGET_USD`` has been spent this month;
- record tokens, cost, latency and outcome for every call, and log no prompt or answer.

Without ``GEMINI_API_KEY`` every call returns None; callers treat that as "AI unavailable".
A refusal for load (the quota is used up, or the model is overloaded) is an expected outside
condition: it is logged at WARNING, and a caller that wants to say "busy" rather than
"unavailable" passes ``raise_when_busy=True`` and catches :class:`GeminiBusyError`.
"""

import time
import uuid
from types import SimpleNamespace
from typing import Any, Optional, TypeVar

from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import BaseModel, ValidationError

from app.constants.ai import (
    CHARACTERS_PER_TOKEN_ESTIMATE,
    GEMINI_RETRY_ATTEMPTS,
    GEMINI_RETRY_INITIAL_DELAY_SECONDS,
    GEMINI_RETRY_MAX_DELAY_SECONDS,
    GEMINI_RETRY_STATUS_CODES,
    AiFeature,
)
from app.core.config import settings
from app.core.logger import get_logger

logger = get_logger("ai")

SchemaT = TypeVar("SchemaT", bound=BaseModel)

_client: Optional[genai.Client] = None

# 429: the quota (per minute or per day) is used up. 503: the model is overloaded.
BUSY_STATUS_CODES = frozenset({429, 503})


class GeminiBusyError(Exception):
    """Gemini refused the call for load, after the client's own retries."""


def is_busy_error(error: Exception) -> bool:
    """True when ``error`` is Gemini refusing for load rather than failing."""
    return isinstance(error, genai_errors.APIError) and error.code in BUSY_STATUS_CODES


def reset_client() -> None:
    """Forget the client, so the next call reads the settings again (tests)."""
    global _client
    _client = None


def get_client() -> Optional[genai.Client]:
    """The shared client, or None when ``GEMINI_API_KEY`` is not set."""
    global _client
    if _client is None and settings.GEMINI_API_KEY:
        _client = genai.Client(
            api_key=settings.GEMINI_API_KEY,
            http_options=types.HttpOptions(
                timeout=int(settings.AI_REQUEST_TIMEOUT_SECONDS * 1000),
                retry_options=types.HttpRetryOptions(
                    attempts=GEMINI_RETRY_ATTEMPTS,
                    initial_delay=GEMINI_RETRY_INITIAL_DELAY_SECONDS,
                    max_delay=GEMINI_RETRY_MAX_DELAY_SECONDS,
                    http_status_codes=GEMINI_RETRY_STATUS_CODES,
                ),
            ),
        )
    return _client


def _token_counts(response: Any) -> tuple[int, int]:
    usage = getattr(response, "usage_metadata", None)
    if usage is None:
        return 0, 0
    input_tokens = usage.prompt_token_count or 0
    output_tokens = (usage.candidates_token_count or 0) + (usage.thoughts_token_count or 0)
    return input_tokens, output_tokens


async def _available_client(feature: AiFeature) -> Optional[genai.Client]:
    """The client, or None without a key or once this month's budget is spent."""
    from app.services import ai_usage_service

    client = get_client()
    if client is None:
        return None
    if await ai_usage_service.is_monthly_budget_spent():
        logger.warning("AI monthly budget is spent; %s skipped", feature)
        return None
    return client


async def _record_call(
    feature: AiFeature,
    model: str,
    user_id: Optional[uuid.UUID],
    response: Any,
    started: float,
    outcome: str,
) -> None:
    from app.services import ai_usage_service

    latency_ms = int((time.monotonic() - started) * 1000)
    input_tokens, output_tokens = _token_counts(response)
    logger.info(
        "Gemini %s on %s: %s, %d in / %d out tokens, %d ms",
        feature,
        model,
        outcome,
        input_tokens,
        output_tokens,
        latency_ms,
    )
    await ai_usage_service.record_usage(
        feature=feature,
        model=model,
        user_id=user_id,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        latency_ms=latency_ms,
        outcome=outcome,
    )


async def generate(
    feature: AiFeature,
    model: str,
    contents: list[Any],
    config: types.GenerateContentConfig,
    *,
    user_id: Optional[uuid.UUID] = None,
    raise_when_busy: bool = False,
) -> Optional[types.GenerateContentResponse]:
    """One call to ``model`` with ``config``; None when AI is unavailable or the call fails.

    With ``raise_when_busy``, a refusal for load raises :class:`GeminiBusyError` instead.
    """
    client = await _available_client(feature)
    if client is None:
        return None

    started = time.monotonic()
    outcome = "ok"
    response = None
    try:
        response = await client.aio.models.generate_content(
            model=model, contents=contents, config=config
        )
        return response
    except Exception as error:  # The SDK raises its own and httpx errors.
        outcome = "error"
        logger.warning("Gemini call for %s failed: %s", feature, type(error).__name__)
        if raise_when_busy and is_busy_error(error):
            raise GeminiBusyError(feature) from error
        return None
    finally:
        await _record_call(feature, model, user_id, response, started, outcome)


async def generate_structured(
    feature: AiFeature,
    model: str,
    contents: list[Any],
    schema: type[SchemaT],
    *,
    user_id: Optional[uuid.UUID] = None,
) -> Optional[SchemaT]:
    """Ask ``model`` for an answer matching ``schema``; None when AI is unavailable or fails."""
    client = await _available_client(feature)
    if client is None:
        return None

    started = time.monotonic()
    outcome = "ok"
    response = None
    try:
        response = await client.aio.models.generate_content(
            model=model,
            contents=contents,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=schema,
                max_output_tokens=settings.AI_MAX_TOKENS,
            ),
        )
        parsed = response.parsed
        result = (
            parsed
            if isinstance(parsed, schema)
            else schema.model_validate_json(response.text or "")
        )
        return result
    except ValidationError:
        outcome = "invalid"
        logger.warning("Gemini answer for %s did not match its schema", feature)
        return None
    except Exception as error:  # The SDK raises its own and httpx errors.
        outcome = "error"
        logger.warning("Gemini call for %s failed: %s", feature, type(error).__name__)
        return None
    finally:
        await _record_call(feature, model, user_id, response, started, outcome)


async def embed(
    feature: AiFeature,
    model: str,
    text: str,
    *,
    user_id: Optional[uuid.UUID] = None,
) -> Optional[list[float]]:
    """The embedding of ``text``; None when AI is unavailable or the call fails.

    Embedding answers carry no token counts, so the ledger is given an estimate of about
    four characters a token: the budget must not see them as free.
    """
    client = await _available_client(feature)
    if client is None:
        return None

    started = time.monotonic()
    outcome = "ok"
    usage = SimpleNamespace(
        usage_metadata=SimpleNamespace(
            prompt_token_count=max(1, len(text) // CHARACTERS_PER_TOKEN_ESTIMATE),
            candidates_token_count=0,
            thoughts_token_count=0,
        )
    )
    try:
        response = await client.aio.models.embed_content(model=model, contents=text)
        embeddings = response.embeddings or []
        values = [float(value) for value in (embeddings[0].values or [])] if embeddings else []
        if not values:
            outcome = "invalid"
            return None
        return values
    except Exception as error:  # The SDK raises its own and httpx errors.
        outcome = "error"
        logger.warning("Gemini call for %s failed: %s", feature, type(error).__name__)
        return None
    finally:
        await _record_call(feature, model, user_id, usage, started, outcome)

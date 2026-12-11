"""The Gemini client: structured answers, failures that degrade, a budget, and no PII sent.

A fake client stands in for Google; nothing here calls the network. The opt-in live check
is in ``tests/test_ai_live.py``.
"""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from google.genai import errors as genai_errors
from google.genai import types
from sqlalchemy import delete, select

from app.constants.ai import GEMINI_RETRY_STATUS_CODES, AiFeature
from app.core.config import settings
from app.core.database import AsyncSessionLocal, async_engine
from app.integrations.ai import gemini_client
from app.models.ai_usage_event_model import AiUsageEvent
from app.schemas.ai_schemas import IssueClassification
from app.services import ai_usage_service, insight_ai_service, issue_ai_service
from app.utils.pii_redaction import redact_personal_numbers

pytestmark = pytest.mark.asyncio

PHOTO = b"\x89PNG\r\n\x1a\nfake"


@pytest_asyncio.fixture(autouse=True)
async def isolated_client_and_ledger(monkeypatch, engine):
    """A key, a fresh client per test, and the ledger rows this test wrote removed after it."""
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "test-key")  # pragma: allowlist secret
    monkeypatch.setattr(settings, "AI_MONTHLY_BUDGET_USD", 1_000_000.0)
    gemini_client.reset_client()
    user_id = uuid.uuid4()
    yield user_id
    gemini_client.reset_client()
    async with AsyncSessionLocal() as session:
        await session.execute(delete(AiUsageEvent).where(AiUsageEvent.user_id == user_id))
        await session.commit()
    await async_engine.dispose()


def _fake_client(monkeypatch, *, parsed=None, text="", error=None):
    usage = SimpleNamespace(
        prompt_token_count=1200, candidates_token_count=80, thoughts_token_count=20
    )
    response = SimpleNamespace(parsed=parsed, text=text, usage_metadata=usage)
    generate = AsyncMock(side_effect=error) if error else AsyncMock(return_value=response)
    client = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content=generate)))
    monkeypatch.setattr(gemini_client, "get_client", lambda: client)
    return generate


async def _ledger(user_id) -> list[AiUsageEvent]:
    async with AsyncSessionLocal() as session:
        return list(
            await session.scalars(select(AiUsageEvent).where(AiUsageEvent.user_id == user_id))
        )


async def test_classification_returns_the_structured_answer_and_records_its_cost(
    monkeypatch, isolated_client_and_ledger
):
    user_id = isolated_client_and_ledger
    _fake_client(
        monkeypatch,
        parsed=IssueClassification(
            issue_type="pothole",
            severity="high",
            confidence=0.9,
            tags=["road", "crater"],
            suggested_description="Deep pothole in the middle of the road",
        ),
    )

    result = await issue_ai_service.classify_issue(PHOTO, "image/png", user_id=user_id)

    assert result["issue_type"] == "pothole"
    assert result["severity"] == "high"
    [event] = await _ledger(user_id)
    assert event.feature == AiFeature.CLASSIFY_PHOTO
    assert event.model == settings.GEMINI_FAST_MODEL
    assert event.outcome == "ok"
    assert (event.input_tokens, event.output_tokens) == (1200, 100)
    assert event.cost_micros == ai_usage_service.calculate_cost_micros(
        settings.GEMINI_FAST_MODEL, 1200, 100
    )


async def test_an_answer_outside_the_schema_degrades_to_the_empty_result(
    monkeypatch, isolated_client_and_ledger
):
    user_id = isolated_client_and_ledger
    _fake_client(monkeypatch, parsed=None, text='{"issue_type": "volcano"}')

    result = await issue_ai_service.classify_issue(PHOTO, user_id=user_id)

    assert result == issue_ai_service.EMPTY_CLASSIFICATION
    [event] = await _ledger(user_id)
    assert event.outcome == "invalid"


async def test_a_provider_failure_degrades_and_is_recorded(monkeypatch, isolated_client_and_ledger):
    user_id = isolated_client_and_ledger
    _fake_client(monkeypatch, error=RuntimeError("503 unavailable"))

    result = await issue_ai_service.verify_resolution(PHOTO, user_id=user_id)

    assert result == issue_ai_service.EMPTY_VERIFICATION
    [event] = await _ledger(user_id)
    assert event.outcome == "error"


async def test_generate_raises_busy_when_gemini_quota_is_used_up_and_caller_asks(
    monkeypatch, isolated_client_and_ledger
):
    user_id = isolated_client_and_ledger
    quota = genai_errors.ClientError(
        429, {"error": {"code": 429, "message": "quota", "status": "RESOURCE_EXHAUSTED"}}
    )
    _fake_client(monkeypatch, error=quota)
    config = types.GenerateContentConfig()

    with pytest.raises(gemini_client.GeminiBusyError):
        await gemini_client.generate(
            AiFeature.CHAT, "model", ["hi"], config, user_id=user_id, raise_when_busy=True
        )
    assert await gemini_client.generate(AiFeature.CHAT, "model", ["hi"], config) is None
    events = await _ledger(user_id)
    assert [event.outcome for event in events] == ["error"]


async def test_generate_returns_none_without_raising_when_failure_is_not_load(
    monkeypatch, isolated_client_and_ledger
):
    bad_request = genai_errors.ClientError(
        400, {"error": {"code": 400, "message": "bad", "status": "INVALID_ARGUMENT"}}
    )
    _fake_client(monkeypatch, error=bad_request)

    result = await gemini_client.generate(
        AiFeature.CHAT, "model", ["hi"], types.GenerateContentConfig(), raise_when_busy=True
    )

    assert result is None


async def test_without_a_key_nothing_is_called_or_recorded(monkeypatch, isolated_client_and_ledger):
    user_id = isolated_client_and_ledger
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "")
    gemini_client.reset_client()

    result = await issue_ai_service.classify_issue(PHOTO, user_id=user_id)

    assert result == issue_ai_service.EMPTY_CLASSIFICATION
    assert await _ledger(user_id) == []


async def test_a_spent_budget_stops_the_call(monkeypatch, isolated_client_and_ledger):
    user_id = isolated_client_and_ledger
    generate = _fake_client(monkeypatch, parsed=None)
    monkeypatch.setattr(settings, "AI_MONTHLY_BUDGET_USD", 0.0)

    result = await issue_ai_service.classify_issue(PHOTO, user_id=user_id)

    assert result == issue_ai_service.EMPTY_CLASSIFICATION
    generate.assert_not_called()


async def test_the_client_has_a_timeout_and_retries_rate_limits_and_server_errors(monkeypatch):
    constructor = MagicMock()
    monkeypatch.setattr(gemini_client.genai, "Client", constructor)

    gemini_client.get_client()

    http_options = constructor.call_args.kwargs["http_options"]
    assert http_options.timeout == int(settings.AI_REQUEST_TIMEOUT_SECONDS * 1000)
    assert http_options.retry_options.http_status_codes == GEMINI_RETRY_STATUS_CODES
    assert 429 in GEMINI_RETRY_STATUS_CODES and 503 in GEMINI_RETRY_STATUS_CODES


async def test_the_insight_summary_uses_the_smart_model_and_sends_only_aggregates(
    monkeypatch, isolated_client_and_ledger
):
    user_id = isolated_client_and_ledger
    generate = _fake_client(monkeypatch, text="  Backlog grew by a third.  ")
    payload = {
        "period_days": 7,
        "throughput": {"opened": 40, "resolved": 30},
        "movement": [{"issue_type": "pothole", "notable": True}, {"notable": False}],
        "anomalies": [],
        "generated_at": "2026-12-04T10:00:00+00:00",
        "recent_descriptions": ["Ravi Patel, mobile 9876543210"],
    }

    summary = await insight_ai_service.summarise_insights(payload, user_id=user_id)

    assert summary == "Backlog grew by a third."
    sent = generate.call_args.kwargs
    assert sent["model"] == settings.GEMINI_SMART_MODEL
    # At the default thinking level the model spent the whole output cap thinking.
    assert sent["config"].thinking_config.thinking_level == types.ThinkingLevel.LOW
    assert "9876543210" not in str(sent["contents"])
    assert "recent_descriptions" not in str(sent["contents"])
    [event] = await _ledger(user_id)
    assert event.feature == AiFeature.INSIGHTS


@pytest.mark.parametrize(
    ("text", "secret", "marker"),
    [
        ("call me on +91 98765 43210 tomorrow", "98765 43210", "[phone]"),
        ("my number 9876543210", "9876543210", "[phone]"),
        ("landline 09876543210", "9876543210", "[phone]"),
        ("aadhaar 1234 5678 9012 please", "1234 5678 9012", "[aadhaar]"),
        ("write to someone@example.com", "someone@example.com", "[email]"),
    ],
)
async def test_personal_numbers_are_removed_before_text_goes_to_a_model(text, secret, marker):
    redacted = redact_personal_numbers(text)

    assert secret not in redacted
    assert marker in redacted


async def test_ordinary_numbers_are_left_alone():
    assert (
        redact_personal_numbers("ward 12, plot 1450, since 2026")
        == "ward 12, plot 1450, since 2026"
    )

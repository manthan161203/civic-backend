"""A fake Gemini client for tests: no network, answers set per test, calls recorded."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from google.genai import types

from app.core.config import settings
from app.integrations.ai import gemini_client
from app.services import ai_usage_service


def text_answer(text):
    """A model turn that answers in text."""
    content = types.Content(role="model", parts=[types.Part.from_text(text=text)])
    return SimpleNamespace(
        text=text,
        function_calls=None,
        candidates=[SimpleNamespace(content=content)],
        usage_metadata=None,
    )


def embedding_answer(values):
    """An embedding answer holding ``values``."""
    return SimpleNamespace(embeddings=[SimpleNamespace(values=list(values))])


def structured_answer(answer):
    """A model turn that answers with ``answer``, a Pydantic model, as structured output."""
    return SimpleNamespace(parsed=answer, text=answer.model_dump_json(), usage_metadata=None)


def tool_request(name, arguments=None):
    """A model turn that asks for one lookup."""
    call = types.FunctionCall(id=f"call-{name}", name=name, args=arguments or {})
    content = types.Content(role="model", parts=[types.Part(function_call=call)])
    return SimpleNamespace(
        text=None,
        function_calls=[call],
        candidates=[SimpleNamespace(content=content)],
        usage_metadata=None,
    )


@pytest.fixture
def fake_gemini(monkeypatch):
    """A configured key, an unspent budget, no ledger writes, and a fake ``generate_content``.

    Each test sets the answers with ``fake_gemini.side_effect``.
    """
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "test-key")  # pragma: allowlist secret
    monkeypatch.setattr(ai_usage_service, "is_monthly_budget_spent", AsyncMock(return_value=False))
    monkeypatch.setattr(ai_usage_service, "record_usage", AsyncMock())
    generate = AsyncMock()
    # Embedding calls: set ``fake_gemini.embed_content.side_effect`` in the test.
    generate.embed_content = AsyncMock()
    models = SimpleNamespace(generate_content=generate, embed_content=generate.embed_content)
    client = SimpleNamespace(aio=SimpleNamespace(models=models))
    monkeypatch.setattr(gemini_client, "get_client", lambda: client)
    return generate

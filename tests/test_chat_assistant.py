"""/api/v1/chat and the legacy /chat: one Gemini turn that may call the caller's scoped tools.

A fake client stands in for Google, so these tests check what the service sends and how it
runs the tools the model asks for, without any network call.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from google.genai import types

from app.constants.enums import UserRole
from app.core.config import settings
from app.integrations.ai import gemini_client
from app.services import ai_usage_service, chat_service
from tests.conftest import auth_header
from tests.support.async_db import make_async_issue, make_async_user

pytest_plugins = ["tests.support.async_db"]

pytestmark = pytest.mark.asyncio


def _text_answer(text):
    content = types.Content(role="model", parts=[types.Part.from_text(text=text)])
    return SimpleNamespace(
        text=text,
        function_calls=None,
        candidates=[SimpleNamespace(content=content)],
        usage_metadata=None,
    )


def _tool_request(name, arguments=None):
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
    """A configured key, an unspent budget, and a fake model whose answers each test sets."""
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "test-key")  # pragma: allowlist secret
    monkeypatch.setattr(ai_usage_service, "is_monthly_budget_spent", AsyncMock(return_value=False))
    monkeypatch.setattr(ai_usage_service, "record_usage", AsyncMock())
    generate = AsyncMock()
    client = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content=generate)))
    monkeypatch.setattr(gemini_client, "get_client", lambda: client)
    return generate


def _tool_results(call) -> list[str]:
    """Every tool result the service sent back to the model in one call."""
    return [
        part.function_response.response["result"]
        for content in call.kwargs["contents"]
        for part in content.parts or []
        if part.function_response is not None
    ]


def _user_text(call) -> str:
    first = call.kwargs["contents"][0]
    return "".join(part.text or "" for part in first.parts)


async def test_chat_reply_comes_back_in_the_envelope_after_one_model_call(
    async_client, async_session, fake_gemini
):
    citizen = await make_async_user(async_session)
    fake_gemini.side_effect = [_text_answer("Your issue is being worked on.")]

    response = await async_client.post(
        "/api/v1/chat", headers=auth_header(citizen), json={"message": "Any news?"}
    )

    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    assert body["data"] == {"reply": "Your issue is being worked on."}
    assert fake_gemini.await_count == 1
    assert fake_gemini.call_args.kwargs["model"] == settings.GEMINI_FAST_MODEL


async def test_legacy_chat_keeps_its_reply_shape(async_client, async_session, fake_gemini):
    citizen = await make_async_user(async_session)
    fake_gemini.side_effect = [_text_answer("Hello")]

    response = await async_client.post(
        "/chat", headers=auth_header(citizen), json={"message": "Hi"}
    )

    assert response.status_code == 200
    assert response.json() == {"reply": "Hello"}


async def test_chat_tool_refuses_team_workload_for_a_citizen(
    async_client, async_session, fake_gemini
):
    citizen = await make_async_user(async_session)
    fake_gemini.side_effect = [_tool_request("team_workload"), _text_answer("I cannot say.")]

    response = await async_client.post(
        "/api/v1/chat", headers=auth_header(citizen), json={"message": "Who is busiest?"}
    )

    assert response.status_code == 200
    [result] = _tool_results(fake_gemini.call_args_list[1])
    assert "administrators only" in result


async def test_citizen_chat_sees_only_their_own_issues(async_client, async_session, fake_gemini):
    citizen = await make_async_user(async_session)
    other_citizen = await make_async_user(async_session)
    mine = await make_async_issue(async_session, citizen)
    theirs = await make_async_issue(async_session, other_citizen)
    fake_gemini.side_effect = [_tool_request("list_issues"), _text_answer("You have one.")]

    await async_client.post(
        "/api/v1/chat", headers=auth_header(citizen), json={"message": "List my issues"}
    )

    [result] = _tool_results(fake_gemini.call_args_list[1])
    assert str(mine.id)[:8] in result
    assert str(theirs.id)[:8] not in result


async def test_chat_loop_stops_at_the_round_limit(async_client, async_session, fake_gemini):
    citizen = await make_async_user(async_session)
    fake_gemini.side_effect = lambda **_: _tool_request("list_issues")

    response = await async_client.post(
        "/api/v1/chat", headers=auth_header(citizen), json={"message": "Keep looking"}
    )

    assert response.status_code == 200
    assert response.json()["data"]["reply"] == chat_service.NO_ANSWER_REPLY
    assert fake_gemini.await_count == chat_service.MAX_TOOL_ROUNDS + 1
    last_config = fake_gemini.call_args_list[-1].kwargs["config"]
    assert (
        last_config.tool_config.function_calling_config.mode == types.FunctionCallingConfigMode.NONE
    )


async def test_chat_runs_a_limited_number_of_tools_per_round(
    async_client, async_session, fake_gemini
):
    citizen = await make_async_user(async_session)
    many_calls = _tool_request("my_rewards")
    many_calls.function_calls = [
        types.FunctionCall(id=f"call-{number}", name="my_rewards", args={}) for number in range(10)
    ]
    fake_gemini.side_effect = [many_calls, _text_answer("Done.")]

    await async_client.post(
        "/api/v1/chat", headers=auth_header(citizen), json={"message": "Points?"}
    )

    results = _tool_results(fake_gemini.call_args_list[1])
    assert len(results) == 10
    assert sum(result.startswith("Points:") for result in results) == (
        chat_service.MAX_TOOL_CALLS_PER_ROUND
    )


async def test_chat_message_is_redacted_before_it_reaches_the_model(
    async_client, async_session, fake_gemini
):
    citizen = await make_async_user(async_session)
    fake_gemini.side_effect = [_text_answer("Noted.")]

    await async_client.post(
        "/api/v1/chat",
        headers=auth_header(citizen),
        json={"message": "Call me on 98765 43210 about the drain"},
    )

    sent = _user_text(fake_gemini.call_args)
    assert "98765" not in sent
    assert "[phone]" in sent
    assert "about the drain" in sent


async def test_chat_puts_an_in_scope_issue_in_the_context_and_leaves_others_out(
    async_client, async_session, async_hierarchy, fake_gemini
):
    ward_admin = await make_async_user(
        async_session,
        UserRole.WARD_ADMIN,
        ward_id=async_hierarchy["ward"].id,
        taluka_id=async_hierarchy["taluka"].id,
        district_id=async_hierarchy["district"].id,
    )
    citizen = await make_async_user(async_session)
    inside = await make_async_issue(
        async_session, citizen, ward_id=async_hierarchy["ward"].id, description="pothole by school"
    )
    outside = await make_async_issue(
        async_session,
        citizen,
        ward_id=async_hierarchy["other_ward"].id,
        description="secret other ward",
    )
    fake_gemini.side_effect = [_text_answer("ok"), _text_answer("ok")]

    for issue in (inside, outside):
        await async_client.post(
            "/api/v1/chat",
            headers=auth_header(ward_admin),
            json={"message": "What is happening?", "issue_id": str(issue.id)},
        )

    inside_instruction, outside_instruction = (
        call.kwargs["config"].system_instruction for call in fake_gemini.call_args_list
    )
    assert "pothole by school" in inside_instruction
    assert "secret other ward" not in outside_instruction


async def test_chat_without_a_key_is_unavailable(async_client, async_session, monkeypatch):
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "")
    gemini_client.reset_client()
    citizen = await make_async_user(async_session)

    versioned = await async_client.post(
        "/api/v1/chat", headers=auth_header(citizen), json={"message": "Hello"}
    )
    legacy = await async_client.post("/chat", headers=auth_header(citizen), json={"message": "Hi"})

    assert versioned.status_code == 503
    assert versioned.json()["success"] is False
    assert legacy.status_code == 200
    assert legacy.json() == {"reply": chat_service.UNAVAILABLE_REPLY}


async def test_chat_turns_are_limited_per_user_per_day_across_both_paths(
    async_client, async_session, fake_gemini, monkeypatch
):
    monkeypatch.setattr(settings, "AI_CHAT_TURNS_PER_USER_PER_DAY", 2)
    citizen = await make_async_user(async_session)
    fake_gemini.side_effect = lambda **_: _text_answer("ok")

    first = await async_client.post(
        "/api/v1/chat", headers=auth_header(citizen), json={"message": "one"}
    )
    second = await async_client.post("/chat", headers=auth_header(citizen), json={"message": "two"})
    third = await async_client.post(
        "/api/v1/chat", headers=auth_header(citizen), json={"message": "three"}
    )

    assert (first.status_code, second.status_code, third.status_code) == (200, 200, 429)
    assert fake_gemini.await_count == 2

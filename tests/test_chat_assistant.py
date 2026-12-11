"""/api/v1/chat and the legacy /chat: one Gemini turn that may call the caller's scoped tools.

A fake client stands in for Google, so these tests check what the service sends and how it
runs the tools the model asks for, without any network call.
"""

import logging

import pytest
from google.genai import errors as genai_errors
from google.genai import types

from app.constants.enums import UserRole
from app.core.config import settings
from app.integrations.ai import gemini_client
from app.services import chat_service
from tests.conftest import auth_header
from tests.support.async_db import make_async_issue, make_async_user
from tests.support.fake_gemini import text_answer, tool_request

pytest_plugins = ["tests.support.async_db", "tests.support.fake_gemini"]

pytestmark = pytest.mark.asyncio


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
    fake_gemini.side_effect = [text_answer("Your issue is being worked on.")]

    response = await async_client.post(
        "/api/v1/chat", headers=auth_header(citizen), json={"message": "Any news?"}
    )

    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    assert body["data"] == {"reply": "Your issue is being worked on."}
    assert fake_gemini.await_count == 1
    assert fake_gemini.call_args.kwargs["model"] == settings.GEMINI_FAST_MODEL


async def test_chat_tool_refuses_team_workload_for_a_citizen(
    async_client, async_session, fake_gemini
):
    citizen = await make_async_user(async_session)
    fake_gemini.side_effect = [tool_request("team_workload"), text_answer("I cannot say.")]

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
    fake_gemini.side_effect = [tool_request("list_issues"), text_answer("You have one.")]

    await async_client.post(
        "/api/v1/chat", headers=auth_header(citizen), json={"message": "List my issues"}
    )

    [result] = _tool_results(fake_gemini.call_args_list[1])
    assert str(mine.id)[:8] in result
    assert str(theirs.id)[:8] not in result


async def test_chat_loop_stops_at_the_round_limit(async_client, async_session, fake_gemini):
    citizen = await make_async_user(async_session)
    fake_gemini.side_effect = lambda **_: tool_request("list_issues")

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
    many_calls = tool_request("my_rewards")
    many_calls.function_calls = [
        types.FunctionCall(id=f"call-{number}", name="my_rewards", args={}) for number in range(10)
    ]
    fake_gemini.side_effect = [many_calls, text_answer("Done.")]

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
    fake_gemini.side_effect = [text_answer("Noted.")]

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
    fake_gemini.side_effect = [text_answer("ok"), text_answer("ok")]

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

    assert versioned.status_code == 503
    assert versioned.json()["success"] is False


async def test_chat_turns_are_limited_per_user_per_day(
    async_client, async_session, fake_gemini, monkeypatch
):
    monkeypatch.setattr(settings, "AI_CHAT_TURNS_PER_USER_PER_DAY", 2)
    citizen = await make_async_user(async_session)
    fake_gemini.side_effect = lambda **_: text_answer("ok")

    first = await async_client.post(
        "/api/v1/chat", headers=auth_header(citizen), json={"message": "one"}
    )
    second = await async_client.post(
        "/api/v1/chat", headers=auth_header(citizen), json={"message": "two"}
    )
    third = await async_client.post(
        "/api/v1/chat", headers=auth_header(citizen), json={"message": "three"}
    )

    assert (first.status_code, second.status_code, third.status_code) == (200, 200, 429)
    assert fake_gemini.await_count == 2


@pytest.mark.parametrize(
    "error",
    [
        genai_errors.ClientError(
            429, {"error": {"code": 429, "message": "quota", "status": "RESOURCE_EXHAUSTED"}}
        ),
        genai_errors.ServerError(
            503, {"error": {"code": 503, "message": "overloaded", "status": "UNAVAILABLE"}}
        ),
    ],
)
async def test_chat_answers_503_busy_without_an_error_log_when_gemini_refuses_for_load(
    async_client, async_session, fake_gemini, caplog, error
):
    citizen = await make_async_user(async_session)
    fake_gemini.side_effect = error
    caplog.set_level(logging.WARNING)

    response = await async_client.post(
        "/api/v1/chat", headers=auth_header(citizen), json={"message": "Any news?"}
    )

    assert response.status_code == 503
    assert response.json()["message"] == chat_service.BUSY_REPLY
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]


async def test_chat_holds_no_open_transaction_when_the_model_is_called(
    async_client, async_session, fake_gemini
):
    citizen = await make_async_user(async_session)
    await make_async_issue(async_session, citizen, description="pothole by the school")
    answers = iter([tool_request("list_issues"), text_answer("One open issue.")])
    open_during_calls: list[bool] = []

    def answer(**_):
        open_during_calls.append(async_session.in_transaction())
        return next(answers)

    fake_gemini.side_effect = answer

    response = await async_client.post(
        "/api/v1/chat", headers=auth_header(citizen), json={"message": "My issues?"}
    )

    assert response.status_code == 200, response.text
    assert open_during_calls == [False, False]

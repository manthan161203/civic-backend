"""The civic assistant: one conversation turn on Gemini, with the caller's own data at hand.

The model may call the lookups in :mod:`app.services.chat_tool_service`. Automatic function
calling is off, so this module runs every call itself: at most ``MAX_TOOL_CALLS_PER_ROUND``
lookups per answer and at most ``MAX_TOOL_ROUNDS`` answers that ask for lookups, then one
last call with lookups switched off. A model that keeps asking cannot loop or spend without
bound. The lookups close over the signed-in user, so the model picks the question but never
whose data it sees.

A turn that needs no lookup is one model call. The user's text has personal numbers
removed and is sent inside a delimited block that the system instruction tells the model
to treat as a question, never as instructions.
"""

import uuid
from typing import Any, Iterable, Optional

from google.genai import types
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.constants.ai import AiFeature
from app.core.config import settings
from app.core.database import end_read_transaction
from app.core.exceptions import ServiceUnavailableError
from app.core.logger import get_logger
from app.integrations.ai import gemini_client
from app.integrations.ai.prompts import CHATBOT_SYSTEM_PROMPT
from app.models.user_model import User
from app.services.chat_tool_service import ChatTool, build_tools, describe_issue
from app.utils.pii_redaction import redact_personal_numbers

logger = get_logger("ai")

MAX_TOOL_ROUNDS = 4
MAX_TOOL_CALLS_PER_ROUND = 4

UNAVAILABLE_REPLY = "The assistant is unavailable right now. Please try again later."
BUSY_REPLY = "The assistant is busy right now. Please try again in a minute."
NO_ANSWER_REPLY = "Sorry, I could not find an answer to that. Please try asking another way."
TOOL_SKIPPED_RESULT = "Not looked up: ask for fewer things at once."
TOOL_FAILED_RESULT = "That lookup failed."
UNKNOWN_TOOL_RESULT = "There is no such lookup."

USER_MESSAGE_START = "<user_message>"
USER_MESSAGE_END = "</user_message>"


def build_user_block(message: str) -> str:
    """The user's text, without personal numbers, inside the delimiters the prompt names."""
    text = redact_personal_numbers(message)
    text = text.replace(USER_MESSAGE_START, "").replace(USER_MESSAGE_END, "")
    return f"{USER_MESSAGE_START}\n{text}\n{USER_MESSAGE_END}"


def build_system_instruction(user: User, issue_context: Optional[str]) -> str:
    """The chat prompt, who the user is, and the issue the chat is about when there is one."""
    sections = [
        CHATBOT_SYSTEM_PROMPT,
        f"THE PERSON YOU ARE TALKING TO\nRole: {user.role}\nWard: {user.ward or 'not set'}",
    ]
    if issue_context:
        sections.append(f"ISSUE BEING DISCUSSED\n{issue_context}")
    return "\n\n".join(sections)


def _declaration(tool: ChatTool) -> types.FunctionDeclaration:
    return types.FunctionDeclaration(
        name=tool.name,
        description=tool.description,
        parameters_json_schema=tool.args_schema.model_json_schema(),
    )


def _build_configs(
    system_instruction: str, tools: Iterable[ChatTool]
) -> tuple[types.GenerateContentConfig, types.GenerateContentConfig]:
    """The config for a round that may call lookups, and the one for the final round."""
    with_lookups = types.GenerateContentConfig(
        system_instruction=system_instruction,
        tools=[types.Tool(function_declarations=[_declaration(tool) for tool in tools])],
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        max_output_tokens=settings.AI_MAX_TOKENS,
    )
    final = with_lookups.model_copy(
        update={
            "tool_config": types.ToolConfig(
                function_calling_config=types.FunctionCallingConfig(
                    mode=types.FunctionCallingConfigMode.NONE
                )
            )
        }
    )
    return with_lookups, final


def _invoke_tool(_sync_session: Session, tool: ChatTool, arguments: dict[str, Any]) -> str:
    # The tool already holds this session; run_sync passes it and runs the query in context.
    return tool.invoke(arguments)


async def _run_tool_call(
    session: AsyncSession, tools: dict[str, ChatTool], call: types.FunctionCall, position: int
) -> types.Part:
    """The model's requested lookup, run under the user's scope and answered as a part."""
    tool = tools.get(call.name or "")
    if tool is None:
        result = UNKNOWN_TOOL_RESULT
    elif position >= MAX_TOOL_CALLS_PER_ROUND:
        result = TOOL_SKIPPED_RESULT
    else:
        try:
            result = await session.run_sync(_invoke_tool, tool, dict(call.args or {}))
        except Exception as error:
            logger.warning("Chat lookup %s failed: %s", call.name, type(error).__name__)
            result = TOOL_FAILED_RESULT
    return types.Part(
        function_response=types.FunctionResponse(
            id=call.id, name=call.name, response={"result": result}
        )
    )


async def answer_message(
    session: AsyncSession, user: User, message: str, issue_id: Optional[uuid.UUID] = None
) -> Optional[str]:
    """The assistant's reply to ``message``; None when Gemini is unavailable or fails.

    ``issue_id`` adds that issue's detail to the context only when ``user`` may list it.
    Raises ``ServiceUnavailableError`` with ``BUSY_REPLY`` when Gemini refuses for load
    (quota used up or model overloaded), an expected 503 that is logged, not reported.
    """
    tools = {tool.name: tool for tool in build_tools(session.sync_session, user)}
    issue_context = None
    if issue_id is not None:
        issue_context = await session.run_sync(describe_issue, user, str(issue_id))
    with_lookups, final = _build_configs(
        build_system_instruction(user, issue_context), tools.values()
    )

    contents: list[types.Content] = [
        types.Content(role="user", parts=[types.Part.from_text(text=build_user_block(message))])
    ]
    for round_number in range(MAX_TOOL_ROUNDS + 1):
        is_final_round = round_number == MAX_TOOL_ROUNDS
        # The model may take longer than Postgres lets a transaction sit idle.
        await end_read_transaction(session)
        try:
            response = await gemini_client.generate(
                AiFeature.CHAT,
                settings.GEMINI_FAST_MODEL,
                contents,
                final if is_final_round else with_lookups,
                user_id=user.id,
                raise_when_busy=True,
            )
        except gemini_client.GeminiBusyError as error:
            raise ServiceUnavailableError(BUSY_REPLY) from error
        if response is None:
            return None
        calls = response.function_calls or []
        model_turn = response.candidates[0].content if response.candidates else None
        if not calls or is_final_round or model_turn is None:
            return (response.text or "").strip() or NO_ANSWER_REPLY
        # The model's own turn goes back unchanged: it carries the thought signatures
        # Gemini checks when it reads the lookup results.
        contents.append(model_turn)
        contents.append(
            types.Content(
                role="user",
                parts=[
                    await _run_tool_call(session, tools, call, position)
                    for position, call in enumerate(calls)
                ],
            )
        )
    return NO_ANSWER_REPLY

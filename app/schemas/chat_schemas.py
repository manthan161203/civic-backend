"""A turn with the civic assistant: the question and the reply (``/api/v1/chat`` and ``/chat``)."""

from typing import Optional
from uuid import UUID

from pydantic import BaseModel, Field

MAX_CHAT_MESSAGE_CHARACTERS = 2000


class ChatRequest(BaseModel):
    message: str = Field(
        ...,
        min_length=1,
        max_length=MAX_CHAT_MESSAGE_CHARACTERS,
        description="The user's question, in English, Hindi or Gujarati",
    )
    issue_id: Optional[UUID] = Field(
        None, description="An issue the question is about; used only if the user may see it"
    )


class ChatResponse(BaseModel):
    reply: str = Field(..., description="The assistant's answer, in the language of the question")

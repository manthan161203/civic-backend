"""Messages between admins."""

import uuid
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

MessageType = Literal["general", "issue", "worker", "incident", "escalation"]
MessageUrgency = Literal["normal", "urgent", "critical"]
RelatedResourceType = Literal["issue", "worker", "incident"]
PREVIEW_LENGTH = 100


class AdminMessageSendRequest(BaseModel):
    receiver_id: uuid.UUID = Field(..., description="An active admin other than you")
    subject: str = Field(..., min_length=1, max_length=255)
    body: str = Field(..., min_length=1, max_length=5000)
    message_type: MessageType = "general"
    is_urgent: MessageUrgency = "normal"
    related_resource_type: Optional[RelatedResourceType] = None
    related_resource_id: Optional[uuid.UUID] = None


class MessagePerson(BaseModel):
    id: uuid.UUID
    name: Optional[str] = None
    role: Optional[str] = None


class RelatedResource(BaseModel):
    type: str
    id: Optional[uuid.UUID] = None


class AdminMessageResponse(BaseModel):
    id: uuid.UUID
    sender: MessagePerson
    receiver: MessagePerson
    subject: str
    body: str
    preview: str = Field(..., description=f"The first {PREVIEW_LENGTH} characters of the body")
    message_type: Optional[str] = None
    is_urgent: Optional[str] = None
    is_read: bool
    created_at: datetime
    related_resource: Optional[RelatedResource] = None


class MessageRecipientResponse(BaseModel):
    """An admin the caller may write to. No phone number or email: a name, a role and a place."""

    id: uuid.UUID
    name: Optional[str] = None
    role: str
    place_name: Optional[str] = Field(
        None, description="The ward, taluka or district they run; null for a super admin"
    )


class UnreadCountResponse(BaseModel):
    unread_count: int

"""Squads: a lead worker and assistants working one large issue together."""

import uuid
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field, model_validator

MAX_SQUAD_ASSISTANTS = 10
SQUAD_NOTES_MAX_LENGTH = 1000


class SquadCreateRequest(BaseModel):
    """Every member must be an active worker inside your area; the lead takes the issue."""

    lead_worker_id: uuid.UUID
    assistant_ids: list[uuid.UUID] = Field(default_factory=list, max_length=MAX_SQUAD_ASSISTANTS)
    notes: Optional[str] = Field(default=None, max_length=SQUAD_NOTES_MAX_LENGTH)

    @model_validator(mode="after")
    def _members_are_distinct(self) -> "SquadCreateRequest":
        members = [self.lead_worker_id, *self.assistant_ids]
        if len(set(members)) != len(members):
            raise ValueError("A worker can be in the squad only once")
        return self


class SquadMember(BaseModel):
    """Admin view: the phone is there so the admin can call the crew."""

    id: uuid.UUID
    name: Optional[str] = None
    phone: Optional[str] = None


class SquadResponse(BaseModel):
    id: uuid.UUID
    issue_id: uuid.UUID
    lead_worker: Optional[SquadMember] = None
    assistants: list[SquadMember]
    status: str
    notes: Optional[str] = None
    created_at: datetime

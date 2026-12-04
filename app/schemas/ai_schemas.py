"""What the models answer with (Gemini fills the first two as structured output), and the
transcription reply."""

from typing import Literal, Optional

from pydantic import BaseModel, Field

from app.constants.enums import Language
from app.schemas.issue_schemas import IssueTypeEnum


class IssueClassification(BaseModel):
    """What a before-photo shows."""

    issue_type: IssueTypeEnum
    severity: Literal["high", "medium", "low"]
    confidence: float = Field(ge=0.0, le=1.0)
    tags: list[str] = Field(default_factory=list, max_length=4)
    suggested_description: Optional[str] = Field(default=None, max_length=200)


class ResolutionVerification(BaseModel):
    """Whether an after-photo shows the problem fixed."""

    is_resolved: bool
    confidence: float = Field(ge=0.0, le=1.0)
    resolution_quality: Literal["good", "partial", "poor"]
    notes: Optional[str] = Field(default=None, max_length=200)


class TranscriptionResponse(BaseModel):
    text: str = Field(..., description="The words spoken; empty when there was no speech")
    language: Language = Field(..., description="The language the audio was transcribed as")

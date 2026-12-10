"""What the models answer with (Gemini fills the first two as structured output), and the
transcription reply."""

import uuid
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


class ResolutionComparison(BaseModel):
    """Whether the after-photo shows the before-photo's problem, at the same place, fixed."""

    is_same_place: bool
    is_resolved: bool
    confidence: float = Field(ge=0.0, le=1.0)
    resolution_quality: Literal["good", "partial", "poor"]
    notes: Optional[str] = Field(default=None, max_length=200)


ModerationCategory = Literal["abuse", "hate", "harassment", "sexual", "threat", "spam", "none"]


class ModerationVerdict(BaseModel):
    """Whether a comment or description may stand without an admin looking at it."""

    is_acceptable: bool
    category: ModerationCategory
    reason: Optional[str] = Field(default=None, max_length=200)


class TranslatedText(BaseModel):
    key: str = Field(max_length=64)
    text: str = Field(max_length=6000)


class TranslationBatch(BaseModel):
    """The model's answer: each text it was sent, translated, under the same key."""

    items: list[TranslatedText] = Field(max_length=210)


class TranslatedComment(BaseModel):
    comment_id: uuid.UUID
    body: str


class IssueTranslationResponse(BaseModel):
    """The issue's words in ``language``; the originals are unchanged and still served."""

    language: Language
    is_available: bool = Field(description="False when AI is off, has no key or failed")
    description: Optional[str] = None
    comments: list[TranslatedComment] = Field(default_factory=list)


class TranscriptionResponse(BaseModel):
    text: str = Field(..., description="The words spoken; empty when there was no speech")
    language: Language = Field(..., description="The language the audio was transcribed as")


REPORT_DESCRIPTION_MAX_LENGTH = 1000


class ReportSuggestion(BaseModel):
    """A draft report from a photo, voice note or text; the citizen edits and files it."""

    issue_type: IssueTypeEnum
    severity: Literal["high", "medium", "low"]
    description: str = Field(
        max_length=REPORT_DESCRIPTION_MAX_LENGTH,
        description="A first line that sums the problem up, then the details, in the citizen's language",
    )
    confidence: float = Field(ge=0.0, le=1.0)


class ReportAssistResponse(BaseModel):
    """Nothing is filed: the app fills the report form with ``suggestion`` for the citizen."""

    is_available: bool = Field(
        description="False when AI is off, has no key, is over budget or failed; fill the form by hand"
    )
    suggestion: Optional[ReportSuggestion] = None
    transcript: Optional[str] = Field(default=None, description="The voice note's words, if any")
    language: Language

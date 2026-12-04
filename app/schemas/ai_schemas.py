"""What the models must answer with: Gemini fills these schemas (structured output)."""

from typing import Literal, Optional

from pydantic import BaseModel, Field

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

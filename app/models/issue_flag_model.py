"""
IssueFlag Model — Reporting inappropriate issues or comments
============================================================
Citizens can flag issues or comments for admin review.
Admins then mark flags as reviewed or dismissed.

Every flag names its issue, a comment flag too: the moderation list is scoped by the
issue. A reader flags an issue, or one comment, once.
"""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Optional

from sqlalchemy import CheckConstraint, DateTime, Enum, ForeignKey, Index, Text, func, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base

if TYPE_CHECKING:
    from app.models.issue_comment_model import IssueComment
    from app.models.issue_model import Issue
    from app.models.user_model import User


class IssueFlag(Base):
    __tablename__ = "issue_flags"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # NULL for a flag AI moderation raised (source "ai"); a citizen's flag always names them.
    reporter_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )

    issue_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("issues.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    comment_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("issue_comments.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )

    reason: Mapped[str] = mapped_column(
        Enum("spam", "inappropriate", "duplicate", "false_report", "other", name="flag_reason"),
        nullable=False,
    )
    details: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(
        Enum("pending", "reviewed", "dismissed", name="flag_status"),
        nullable=False,
        default="pending",
        index=True,
    )
    source: Mapped[str] = mapped_column(
        Enum("citizen", "ai", name="flag_source"),
        nullable=False,
        default="citizen",
        server_default="citizen",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        CheckConstraint(
            "source = 'ai' OR reporter_id IS NOT NULL", name="ck_issue_flags_citizen_reporter"
        ),
        # AI moderation flags an issue's description, or a comment, once.
        Index(
            "uq_issue_flags_ai_issue",
            "issue_id",
            unique=True,
            postgresql_where=text("source = 'ai' AND comment_id IS NULL"),
        ),
        Index(
            "uq_issue_flags_ai_comment",
            "comment_id",
            unique=True,
            postgresql_where=text("source = 'ai' AND comment_id IS NOT NULL"),
        ),
        Index(
            "uq_issue_flags_reporter_issue",
            "reporter_id",
            "issue_id",
            unique=True,
            postgresql_where=text("comment_id IS NULL"),
        ),
        Index(
            "uq_issue_flags_reporter_comment",
            "reporter_id",
            "comment_id",
            unique=True,
            postgresql_where=text("comment_id IS NOT NULL"),
        ),
    )

    reporter: Mapped[Optional["User"]] = relationship("User")
    issue: Mapped["Issue"] = relationship("Issue")
    comment: Mapped[Optional["IssueComment"]] = relationship("IssueComment")

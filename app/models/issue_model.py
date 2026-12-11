"""
Issue Model — Civic issue reported by a citizen
================================================
Covers the full lifecycle of a civic complaint:

    open → assigned → in_progress → resolved → closed

Key design decisions:
- ``before_photos`` / ``after_photos`` are JSON arrays of URLs (Cloudinary or local).
- AI fields (``ai_*``) are populated asynchronously after photo upload — never set by clients.
- ``parent_issue_id`` links duplicates back to the original issue.
- ``ward_id`` FK is the structured reference; ``ward`` string is kept for display/backward compat.
- ``upvote_count`` is a denormalized counter updated by IssueVote inserts/deletes.
- Soft-delete: ``is_deleted=True`` hides issues from all views but preserves audit data.
"""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    event,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSON, REAL, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.constants.issues import UNNAMED_WORKER_LABEL
from app.core.time import now_utc
from app.core.database import Base

if TYPE_CHECKING:
    from app.models.issue_comment_model import IssueComment
    from app.models.issue_vote_model import IssueVote
    from app.models.notification_model import Notification
    from app.models.user_model import User


class Issue(Base):
    __tablename__ = "issues"
    # Indexes for the hot reads (migration g5b6c7d8e9): the map and duplicate check search a
    # bounding box, admin lists filter a ward by status and age, "my issues" and the daily
    # limit read one reporter's newest, search matches text anywhere in a description or
    # address, and duplicates point at their parent.
    __table_args__ = (
        Index(
            "ix_issues_live_location",
            "latitude",
            "longitude",
            postgresql_where=text("is_deleted = false"),
        ),
        Index("ix_issues_parent_issue_id", "parent_issue_id"),
        Index(
            "ix_issues_awaiting_moderation",
            "created_at",
            postgresql_where=text("moderated_at IS NULL"),
        ),
        Index("ix_issues_ward_status_created", "ward_id", "status", "created_at"),
        Index("ix_issues_reporter_created", "reporter_id", "created_at"),
        Index(
            "ix_issues_live_upvotes",
            "upvote_count",
            postgresql_where=text("is_deleted = false"),
        ),
        Index(
            "ix_issues_description_trgm",
            "description",
            postgresql_using="gin",
            postgresql_ops={"description": "gin_trgm_ops"},
        ),
        Index(
            "ix_issues_address_trgm",
            "address",
            postgresql_using="gin",
            postgresql_ops={"address": "gin_trgm_ops"},
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # RESTRICT, stated explicitly. This was the only user FK in the codebase
    # with no `ondelete` at all — every sibling declares one (Notification
    # CASCADE, IssueVote CASCADE, Geofence SET NULL, even Issue.blocked_by_id
    # SET NULL) — so it silently inherited NO ACTION.
    #
    # The behaviour is the same, but the intent now is not ambiguous: an issue
    # is a civic record and must outlive its reporter's account, so a hard
    # DELETE of a user who has reported anything is refused. Account removal is
    # a soft delete (DELETE /auth/account), which is what the erasure path uses.
    reporter_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    assigned_worker_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id"), nullable=True, index=True
    )
    parent_issue_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("issues.id"), nullable=True
    )

    issue_type: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        index=True,
    )
    severity: Mapped[str] = mapped_column(
        Enum("high", "medium", "low", name="issue_severity"),
        nullable=False,
        default="medium",
    )
    priority: Mapped[str] = mapped_column(
        Enum("urgent", "high", "medium", "low", name="issue_priority"),
        nullable=False,
        default="medium",
    )
    status: Mapped[str] = mapped_column(
        Enum("open", "assigned", "in_progress", "resolved", "closed", name="issue_status"),
        nullable=False,
        default="open",
        index=True,
    )

    # Custom label when issue_type is "other" (citizen-provided)
    custom_issue_type_label: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)

    # Department routing: matches worker department for targeted assignment
    department: Mapped[Optional[str]] = mapped_column(String(50), nullable=True, index=True)

    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    latitude: Mapped[float] = mapped_column(Float, nullable=False)
    longitude: Mapped[float] = mapped_column(Float, nullable=False)
    address: Mapped[Optional[str]] = mapped_column(String, nullable=True)

    # Legacy string ward (display / backward compat)
    ward: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)

    # Structured FK to Ward (used for hierarchy scoping)
    ward_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("wards.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    before_photos: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    after_photos: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)

    # AI classification results (before photo)
    ai_issue_type: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    ai_severity: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    ai_confidence: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    ai_suggested_description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # AI resolution verification results (after photo)
    ai_is_resolved: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    ai_resolution_quality: Mapped[Optional[str]] = mapped_column(
        String, nullable=True
    )  # good / partial / poor
    ai_resolution_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # When AI moderation read the description; NULL means not yet (moderation_job).
    moderated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # The description's GEMINI_EMBEDDING_MODEL embedding, for duplicates by meaning; NULL when
    # there was no description, the feature was off, or the model did not answer.
    description_embedding: Mapped[Optional[list[float]]] = mapped_column(
        ARRAY(REAL), nullable=True, deferred=True
    )

    resolution_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    citizen_rating: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    # Upvotes (denormalized counter, incremented by trigger logic in app)
    upvote_count: Mapped[int] = mapped_column(Integer, server_default="0", nullable=False)

    is_duplicate: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Escalation
    is_escalated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    escalated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    escalation_level: Mapped[int] = mapped_column(
        Integer, server_default="0", nullable=False
    )  # 0=none, 1=ward, 2=taluka, 3=district
    # SOS / Emergency Hazard
    is_sos: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    sos_radius_notified: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )  # True once nearby citizens alerted

    # Blocked by worker — with admin resolution tracking
    is_blocked: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)
    blocked_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    blocked_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )  # When worker blocked
    blocked_by_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )  # Worker who blocked

    # Admin unblock tracking
    unblocked_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )  # When admin unblocked
    unblocked_by_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )  # Admin who unblocked
    admin_unblock_note: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True
    )  # Admin's reason for unblocking
    block_resolved_by: Mapped[Optional[str]] = mapped_column(
        String(50), nullable=True
    )  # 'reassign' | 'unblock' | 'resolve' | 'other'

    # Rejection tracking — auto-escalates after 3 rejections
    reassignment_count: Mapped[int] = mapped_column(Integer, server_default="0", nullable=False)

    # When the current worker was assigned. Stamped by the event listener at the
    # bottom of this module so no assignment path can forget it.
    #
    # Two things depend on it. The reclaim pass in app/main.py uses it to find
    # assignments a worker never started, which is the feature the (deleted)
    # app/services/worker_utils.py claimed to provide by querying a `queued_at`
    # column and a `queued` status that have never existed. And the fast_resolve
    # reward measures elapsed work from here — it previously measured from
    # updated_at, which `onupdate=func.now()` had just set to the same instant
    # as resolved_at, so every resolution scored 0.0 hours and earned the bonus.
    assigned_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    # When work started: set when the issue moves to in progress, cleared when it opens
    # again (``set_issue_status``). The timeline's "Worker started working" step.
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # JSON list of worker UUIDs (as strings) who have rejected this issue — used to
    # exclude all prior rejecters when finding the next worker, not just the last one.
    # server_default must be a text() clause, not a plain string. As a string,
    # SQLAlchemy quotes it as a literal and the embedded quotes get doubled,
    # emitting `DEFAULT '''[]'''` — which Postgres rejects as invalid JSON. The
    # live table was created by a migration so the app never hit this, but it
    # made Base.metadata.create_all() fail outright, which is how the test suite
    # builds its schema. The database's actual default is `'[]'::json`.
    rejected_by_ids: Mapped[list[str]] = mapped_column(
        JSON, default=list, nullable=False, server_default=text("'[]'::json")
    )

    # Soft-delete — admin can remove an issue without destroying citizen records
    is_deleted: Mapped[bool] = mapped_column(Boolean, server_default="false", nullable=False)
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    reporter: Mapped["User"] = relationship(
        "User", foreign_keys=[reporter_id], back_populates="reported_issues"
    )
    assigned_worker: Mapped[Optional["User"]] = relationship(
        "User", foreign_keys=[assigned_worker_id], back_populates="assigned_issues"
    )
    notifications: Mapped[list["Notification"]] = relationship(
        "Notification", back_populates="issue"
    )
    comments: Mapped[list["IssueComment"]] = relationship(
        "IssueComment",
        back_populates="issue",
        cascade="all, delete-orphan",
        order_by="IssueComment.created_at",
    )
    votes: Mapped[list["IssueVote"]] = relationship(
        "IssueVote", back_populates="issue", cascade="all, delete-orphan"
    )

    @property
    def assigned_worker_name(self) -> str | None:
        if self.assigned_worker is not None:
            return self.assigned_worker.name or UNNAMED_WORKER_LABEL
        return None


@event.listens_for(Issue.assigned_worker_id, "set")
def _stamp_assigned_at(target: "Issue", value, oldvalue, _initiator):
    """Keep ``assigned_at`` in step with ``assigned_worker_id`` automatically.

    There are eight places in the codebase that assign a worker — auto-routing,
    two admin paths, bulk assign, squad creation, worker accept, the issue PATCH
    handler and offline sync — and more will be added. Requiring each of them to
    remember a second write is how columns like this drift out of sync. Doing it
    here means an assignment cannot happen without the timestamp.

    Clearing the worker clears the timestamp, so a reclaimed or unassigned issue
    does not look like it has been sitting assigned since whenever it last was.
    """
    if value is None:
        target.assigned_at = None
    elif value != oldvalue:
        target.assigned_at = now_utc()

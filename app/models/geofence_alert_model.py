"""
GeofenceAlert — a record that a zone broadcast happened
=======================================================

``POST /admin/notifications/geofence`` fans a push out to everyone inside a
circle and returned a recipient count that existed only in that HTTP response.
Nothing was persisted, so there was no way to answer "how often is this zone
being alerted?", "who sent the one that went out on Tuesday?", or "did that
flood warning actually reach anyone?" — and no way to build them later, because
the data was never written down.

One row per dispatch. ``geofence_id`` is nullable because the endpoint
broadcasts to an **ad-hoc circle**, not necessarily to a saved ``Geofence``: the
centre, radius, title and body are all request parameters. Storing the circle
alongside the optional zone id means a broadcast is still auditable when it did
not correspond to a saved zone at all.

The jurisdiction columns mirror ``Geofence`` for the same reason they exist
there — ``apply_admin_scope`` filters on whichever column matches the caller's
tier, so an alert has to carry the full chain to be visible to every level above
its sender. They record the *sender's* jurisdiction, which is what an audit of
"who did this" needs.

There is no backfill. Every broadcast before this table existed left no trace.
"""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Optional

from sqlalchemy import DateTime, Float, ForeignKey, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base

if TYPE_CHECKING:
    from app.models.geofence_model import Geofence
    from app.models.user_model import User


class GeofenceAlert(Base):
    """One geofence broadcast."""

    __tablename__ = "geofence_alerts"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)

    # NULL when the broadcast targeted an ad-hoc circle rather than a saved
    # zone. SET NULL rather than CASCADE: deleting a zone must not erase the
    # record that it was used to alert people.
    geofence_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("geofences.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    # The circle as actually broadcast. Kept even when geofence_id is set, so
    # the record still describes what happened after the zone is moved or
    # resized — an alert is a historical fact, not a view of current config.
    latitude: Mapped[float] = mapped_column(Float, nullable=False)
    longitude: Mapped[float] = mapped_column(Float, nullable=False)
    radius_km: Mapped[float] = mapped_column(Float, nullable=False)

    title: Mapped[str] = mapped_column(String(200), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)

    sent_by_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    recipients_notified: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Non-zero means some pushes failed. Previously this number was logged and
    # discarded, so a broadcast that reached nobody looked identical to one that
    # reached everybody.
    recipients_failed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Sender's jurisdiction at the time of sending — see the module docstring.
    ward_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("wards.id", ondelete="SET NULL"), nullable=True, index=True
    )
    taluka_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("talukas.id", ondelete="SET NULL"), nullable=True, index=True
    )
    district_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("districts.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )

    geofence: Mapped[Optional["Geofence"]] = relationship("Geofence")
    sent_by: Mapped[Optional["User"]] = relationship("User")

    def __repr__(self) -> str:
        return f"<GeofenceAlert {self.id} zone={self.geofence_id} sent={self.recipients_notified}>"

"""
Location Models — District / Taluka / Ward hierarchy
=====================================================
Represents the administrative geography:

    State (config)
    └── District
        └── Taluka
            └── Ward

Admins are scoped to one level of this hierarchy.
"""

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, Float, ForeignKey, Integer, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class District(Base):
    __tablename__ = "districts"
    # Creating a place checked "does it exist?" and then inserted; two requests both passed.
    __table_args__ = (UniqueConstraint("name", "state_name", name="uq_districts_name_state"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    state_name: Mapped[str] = mapped_column(String(100), nullable=False, server_default="Gujarat")
    centroid_lat: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    centroid_lon: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    talukas: Mapped[list["Taluka"]] = relationship(
        "Taluka", back_populates="district", cascade="all, delete-orphan"
    )


class Taluka(Base):
    __tablename__ = "talukas"
    __table_args__ = (UniqueConstraint("district_id", "name", name="uq_talukas_district_name"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    district_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("districts.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    centroid_lat: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    centroid_lon: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    district: Mapped["District"] = relationship("District", back_populates="talukas")
    wards: Mapped[list["Ward"]] = relationship(
        "Ward", back_populates="taluka", cascade="all, delete-orphan"
    )


class Ward(Base):
    __tablename__ = "wards"
    __table_args__ = (UniqueConstraint("taluka_id", "ward_number", name="uq_wards_taluka_number"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    ward_number: Mapped[int] = mapped_column(Integer, nullable=False)
    centroid_lat: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    centroid_lon: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    taluka_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("talukas.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    taluka: Mapped["Taluka"] = relationship("Taluka", back_populates="wards")

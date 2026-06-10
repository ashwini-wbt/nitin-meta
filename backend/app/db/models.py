"""ORM models — one table per concept the app stores.

  meta_users       - one row per Meta user_id that has ever logged in
  oauth_sessions   - cookie-keyed session rows (replaces .session_store.json)
  calendar_setups  - the pre-built year calendar per (user, ad_account)
  ad_uploads       - tracker for every ad pushed via this app
"""
from __future__ import annotations

import datetime as dt
from typing import Any, Optional

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func

from .base import Base


class MetaUser(Base):
    __tablename__ = "meta_users"

    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_name: Mapped[Optional[str]] = mapped_column(String(255))
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    sessions: Mapped[list["OAuthSession"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    setups: Mapped[list["CalendarSetup"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    uploads: Mapped[list["AdUpload"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )


class OAuthSession(Base):
    __tablename__ = "oauth_sessions"

    session_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[Optional[str]] = mapped_column(
        String(64), ForeignKey("meta_users.user_id", ondelete="SET NULL"), index=True
    )
    access_token: Mapped[Optional[str]] = mapped_column(Text)
    token_expires_at: Mapped[Optional[dt.datetime]] = mapped_column(
        DateTime(timezone=True)
    )
    oauth_state: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    user: Mapped[Optional[MetaUser]] = relationship(back_populates="sessions")


class CalendarSetup(Base):
    __tablename__ = "calendar_setups"
    __table_args__ = (
        UniqueConstraint("user_id", "ad_account_id", "year", name="uq_setup_user_acct_year"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("meta_users.user_id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    ad_account_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    page_id: Mapped[Optional[str]] = mapped_column(String(64))
    year: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    progress_done: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    progress_total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error: Mapped[Optional[str]] = mapped_column(Text)
    started_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime(timezone=True))

    # The actual calendar: maps month-key -> {campaign_id, name}
    # and date-key -> {campaign_id, adset_id, name, month}
    by_month: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    by_date: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)

    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    user: Mapped[MetaUser] = relationship(back_populates="setups")
    campaigns: Mapped[list["Campaign"]] = relationship(
        back_populates="setup",
        cascade="all, delete-orphan",
    )


class Campaign(Base):
    """One row per pre-built monthly campaign (Meta side)."""

    __tablename__ = "campaigns"
    __table_args__ = (
        UniqueConstraint(
            "calendar_setup_id", "month_key", name="uq_campaign_setup_month"
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    calendar_setup_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("calendar_setups.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # The actual Meta API id (e.g. "23842934729")
    meta_campaign_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    month_key: Mapped[str] = mapped_column(String(7), nullable=False)  # "YYYY-MM"
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    objective: Mapped[Optional[str]] = mapped_column(String(64))
    status: Mapped[Optional[str]] = mapped_column(String(16))
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    setup: Mapped[CalendarSetup] = relationship(back_populates="campaigns")
    ad_sets: Mapped[list["AdSet"]] = relationship(
        back_populates="campaign",
        cascade="all, delete-orphan",
    )


class AdSet(Base):
    """One row per pre-built daily ad set (Meta side)."""

    __tablename__ = "ad_sets"
    __table_args__ = (
        UniqueConstraint("campaign_id", "date_key", name="uq_adset_campaign_date"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    campaign_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("campaigns.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # The actual Meta API id
    meta_adset_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    date_key: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    daily_budget_minor: Mapped[Optional[int]] = mapped_column(Integer)
    optimization_goal: Mapped[Optional[str]] = mapped_column(String(64))
    billing_event: Mapped[Optional[str]] = mapped_column(String(64))
    status: Mapped[Optional[str]] = mapped_column(String(16))
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    campaign: Mapped[Campaign] = relationship(back_populates="ad_sets")


class AdUpload(Base):
    __tablename__ = "ad_uploads"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("meta_users.user_id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    ad_account_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)

    # Form fields
    ad_name: Mapped[str] = mapped_column(String(255), nullable=False)
    date: Mapped[Optional[str]] = mapped_column(String(10))   # YYYY-MM-DD
    product: Mapped[Optional[str]] = mapped_column(String(255))
    format: Mapped[Optional[str]] = mapped_column(String(32))
    source: Mapped[Optional[str]] = mapped_column(String(255))
    primary_text: Mapped[Optional[str]] = mapped_column(Text)
    headline: Mapped[Optional[str]] = mapped_column(Text)
    landing_page_url: Mapped[Optional[str]] = mapped_column(Text)
    file_drive_link: Mapped[Optional[str]] = mapped_column(Text)
    live_status: Mapped[Optional[str]] = mapped_column(String(16))

    # Results from Meta
    campaign_id: Mapped[Optional[str]] = mapped_column(String(64))
    adset_id: Mapped[Optional[str]] = mapped_column(String(64))
    ad_id: Mapped[Optional[str]] = mapped_column(String(64))

    uploaded_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    user: Mapped[MetaUser] = relationship(back_populates="uploads")

class UploadBatch(Base):
    __tablename__ = "upload_batches"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    batch_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False, unique=True)
    user_id: Mapped[Optional[str]] = mapped_column(String(100), index=True)
    ad_account_id: Mapped[Optional[str]] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(50), default="pending")
    total_count: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

class UploadJob(Base):
    __tablename__ = "upload_jobs"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    batch_id: Mapped[str] = mapped_column(String(36), ForeignKey("upload_batches.batch_id"), index=True, nullable=False)
    status: Mapped[str] = mapped_column(String(50), default="pending")
    stage: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    error_log: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

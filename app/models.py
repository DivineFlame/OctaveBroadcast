"""Database tables."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy import true as sa_true
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_id() -> str:
    return uuid.uuid4().hex


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Workspace(Base):
    """One person or client: their own avatars, plays (Dograh workflows), links, results and limits."""

    __tablename__ = "workspaces"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(200))
    contact_name: Mapped[str] = mapped_column(String(200), default="")
    contact_email: Mapped[str] = mapped_column(String(255), default="")
    contact_phone: Mapped[str] = mapped_column(String(50), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Limits: None means unlimited
    max_avatars: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_plays: Mapped[int | None] = mapped_column(Integer, nullable=True)
    monthly_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Avatar(Base):
    __tablename__ = "avatars"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="RESTRICT"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    # uploaded -> queued -> processing -> ready | failed
    status: Mapped[str] = mapped_column(String(20), default="uploaded", index=True)
    progress: Mapped[int] = mapped_column(Integer, default=0)
    message: Mapped[str] = mapped_column(Text, default="")
    source_filename: Mapped[str] = mapped_column(String(255), default="")
    source_path: Mapped[str] = mapped_column(String(500), default="")
    # Consent record (who confirmed the face and voice are theirs)
    consent_name: Mapped[str] = mapped_column(String(200), default="")
    consent_text: Mapped[str] = mapped_column(Text, default="")
    consent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Optional manual time ranges (seconds) for the idle and listening loops
    idle_start: Mapped[float | None] = mapped_column(Float, nullable=True)
    idle_end: Mapped[float | None] = mapped_column(Float, nullable=True)
    listen_start: Mapped[float | None] = mapped_column(Float, nullable=True)
    listen_end: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Filled in by the worker
    duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    patch_count: Mapped[int] = mapped_column(Integer, default=0)
    pack_bytes: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    plays: Mapped[list["Play"]] = relationship(back_populates="avatar")
    workspace: Mapped[Workspace] = relationship()


class Play(Base):
    """A broadcast: one script/agent in Dograh, shown with one avatar."""

    __tablename__ = "plays"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="RESTRICT"), index=True)
    slug: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(200))
    title: Mapped[str] = mapped_column(String(200), default="")
    avatar_id: Mapped[str | None] = mapped_column(ForeignKey("avatars.id", ondelete="SET NULL"), nullable=True)
    # Parsed from the Dograh embed snippet
    widget_src: Mapped[str] = mapped_column(String(500), default="")
    widget_attrs: Mapped[str] = mapped_column(Text, default="{}")  # JSON object of data-* attributes
    # Websites allowed to embed this play in an iframe (one origin per line, e.g. https://www.example.com)
    embed_origins: Mapped[str] = mapped_column(Text, default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Ads around the avatar: seconds before the next ad on the same side
    ad_rotate_seconds: Mapped[int] = mapped_column(Integer, default=8, server_default="8")
    # Show the ads at all (switched in admin; when off the avatar gets the whole screen)
    ads_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default=sa_true())
    # Welcome clip played the moment a viewer taps Start, while the voice call connects (file in DATA_DIR/intros)
    intro_file: Mapped[str] = mapped_column(String(80), default="", server_default="")
    intro_seconds: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    avatar: Mapped[Avatar | None] = relationship(back_populates="plays")
    workspace: Mapped[Workspace] = relationship()
    runs: Mapped[list["Run"]] = relationship(back_populates="play", cascade="all, delete-orphan")
    script: Mapped["PlayScript | None"] = relationship(back_populates="play", cascade="all, delete-orphan",
                                                       uselist=False)
    ads: Mapped[list["PlayAd"]] = relationship(back_populates="play", cascade="all, delete-orphan",
                                               order_by="PlayAd.sort_order")


class PlayAd(Base):
    """An image or GIF shown beside the avatar on one side of the talk page."""

    __tablename__ = "play_ads"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    play_id: Mapped[str] = mapped_column(ForeignKey("plays.id", ondelete="CASCADE"), index=True)
    side: Mapped[str] = mapped_column(String(10))                   # top | bottom | left | right
    filename: Mapped[str] = mapped_column(String(100))              # under ads_dir/<play_id>/
    original_name: Mapped[str] = mapped_column(String(255), default="")
    width: Mapped[int] = mapped_column(Integer, default=0)
    height: Mapped[int] = mapped_column(Integer, default=0)
    animated: Mapped[bool] = mapped_column(Boolean, default=False)
    bytes: Mapped[int] = mapped_column(Integer, default=0)
    link_url: Mapped[str] = mapped_column(String(500), default="")
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    clicks: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    play: Mapped[Play] = relationship(back_populates="ads")


class PlayScript(Base):
    """The play's script and FAQ, from which the Dograh prompts and workflow are generated."""

    __tablename__ = "play_scripts"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    play_id: Mapped[str] = mapped_column(ForeignKey("plays.id", ondelete="CASCADE"), unique=True, index=True)
    persona_name: Mapped[str] = mapped_column(String(200), default="")
    greeting: Mapped[str] = mapped_column(Text, default="")
    closing: Mapped[str] = mapped_column(Text, default="")
    languages: Mapped[str] = mapped_column(String(10), default="both")   # en | hi | both
    script_text: Mapped[str] = mapped_column(Text, default="")
    faq_text: Mapped[str] = mapped_column(Text, default="")
    kb_mode: Mapped[str] = mapped_column(String(20), default="prompt")   # prompt | documents
    document_uuids: Mapped[str] = mapped_column(Text, default="")        # one per line
    # Set once the workflow has been created in Dograh through its API
    dograh_workflow_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    dograh_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    play: Mapped[Play] = relationship(back_populates="script")


class Run(Base):
    """One viewing of a play by one visitor (one Dograh web call)."""

    __tablename__ = "runs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    token: Mapped[str] = mapped_column(String(64))
    play_id: Mapped[str] = mapped_column(ForeignKey("plays.id", ondelete="CASCADE"), index=True)
    # Copied from the play when the run opens, so usage stays with the workspace
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    viewer_id: Mapped[str] = mapped_column(String(120), default="", index=True)
    viewer_name: Mapped[str] = mapped_column(String(120), default="")
    source: Mapped[str] = mapped_column(String(120), default="")
    # opened -> started -> connected -> ended | failed
    status: Mapped[str] = mapped_column(String(20), default="opened", index=True)
    workflow_run_id: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    user_agent: Mapped[str] = mapped_column(String(400), default="")
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    connected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    # From the Dograh webhook
    disposition: Mapped[str] = mapped_column(String(120), default="")
    transcript_url: Mapped[str] = mapped_column(String(1000), default="")
    recording_url: Mapped[str] = mapped_column(String(1000), default="")
    webhook_payload: Mapped[str] = mapped_column(Text, default="")
    webhook_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    play: Mapped[Play] = relationship(back_populates="runs")
    workspace: Mapped[Workspace] = relationship()


class WebhookEvent(Base):
    """Every Dograh webhook call, kept even when it can't be matched to a run yet."""

    __tablename__ = "webhook_events"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    ob_run: Mapped[str] = mapped_column(String(64), default="", index=True)
    workflow_run_id: Mapped[str] = mapped_column(String(120), default="", index=True)
    run_id: Mapped[str | None] = mapped_column(ForeignKey("runs.id", ondelete="SET NULL"), nullable=True, index=True)
    payload: Mapped[str] = mapped_column(Text, default="")

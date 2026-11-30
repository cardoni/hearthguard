"""Async SQLAlchemy 2.0 ORM models for Postgres (and SQLite test harnesses)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import BigInteger, Boolean, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """Shared SQLAlchemy declarative metadata."""


class HomeRow(Base):
    """Residence/household configuration (multi-tenant via `org_id`)."""

    __tablename__ = "homes"

    home_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    org_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="family_default", index=True
    )
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, default="America/Los_Angeles")
    blur_faces_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    incident_retention_days: Mapped[int] = mapped_column(Integer, nullable=False, default=30)
    thresholds_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    updated_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)


class RingAccountRow(Base):
    """Ring linked account keyed strictly by stable `ring_account_id` (never email/name).

    Tokens are stored AES-256-GCM encrypted with `token_kid` and refreshed exclusively
    under a Postgres transaction advisory lock (`token_version` optimistic fence).
    """

    __tablename__ = "ring_accounts"

    ring_account_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    home_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("homes.home_id", ondelete="CASCADE"), nullable=False, index=True
    )
    org_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="family_default", index=True
    )
    linking_mode: Mapped[str] = mapped_column(
        String(32), nullable=False, default="partner_initiated_pkce"
    )
    auth_status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="ACTIVE", index=True
    )
    access_token_enc: Mapped[str] = mapped_column(Text, nullable=False)
    refresh_token_enc: Mapped[str] = mapped_column(Text, nullable=False)
    token_kid: Mapped[str] = mapped_column(String(32), nullable=False)
    token_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    expires_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    scopes_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    last_refresh_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    updated_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)


class CameraRow(Base):
    """Registered camera across Ring Partner API, LAN RTSP, or future bespoke edge hardware."""

    __tablename__ = "cameras"

    camera_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    home_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("homes.home_id", ondelete="CASCADE"), nullable=False, index=True
    )
    ring_account_id: Mapped[str | None] = mapped_column(
        String(128), ForeignKey("ring_accounts.ring_account_id", ondelete="SET NULL"), nullable=True
    )
    org_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="family_default", index=True
    )
    room_name: Mapped[str] = mapped_column(String(128), nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False, default="ring_partner")
    power_source: Mapped[str] = mapped_column(String(24), nullable=False, default="unknown")
    online_status: Mapped[str] = mapped_column(String(24), nullable=False, default="online")
    has_active_plan: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    motion_events_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    recording_access_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    component_ids_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    zones_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    thresholds_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    warnings_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    last_seen_at_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    updated_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)


class WebhookDedupeRow(Base):
    """Idempotency ledger for Ring webhook `request_id` (7-day retention index)."""

    __tablename__ = "webhook_dedupe"

    request_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    provider: Mapped[str] = mapped_column(String(32), nullable=False, default="ring_partner")
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    camera_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    received_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)


class VisionJobRow(Base):
    """Durable Postgres job queue consumed via `FOR UPDATE SKIP LOCKED` + `LISTEN/NOTIFY`."""

    __tablename__ = "vision_jobs"
    __table_args__ = (Index("ix_vision_jobs_claim", "status", "available_at_ms", "created_at_ms"),)

    job_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    home_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    camera_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    job_type: Mapped[str] = mapped_column(String(48), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="PENDING")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    available_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    locked_by: Mapped[str | None] = mapped_column(String(96), nullable=True)
    locked_at_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    completed_at_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class TelemetryEventRow(Base):
    """Persisted ADR-005 TelemetryEvents emitted by cloud or future edge VisionPipelines."""

    __tablename__ = "telemetry_events"
    __table_args__ = (Index("ix_telemetry_home_ts", "home_id", "timestamp_ms"),)

    event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    org_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="family_default", index=True
    )
    home_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    camera_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    room_name: Mapped[str] = mapped_column(String(128), nullable=False)
    event_type: Mapped[str] = mapped_column(String(48), nullable=False, index=True)
    camera_state: Mapped[str] = mapped_column(String(24), nullable=False)
    down_tier: Mapped[str] = mapped_column(String(32), nullable=False, default="NONE")
    timestamp_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)


def row_to_dict(row: Base) -> dict[str, Any]:
    """Utility serializer for structured logging and diagnostics (never log raw tokens)."""
    return {c.name: getattr(row, c.name) for c in row.__table__.columns}

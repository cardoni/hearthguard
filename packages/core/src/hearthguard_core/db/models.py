"""Async SQLAlchemy 2.0 ORM models for Postgres (and SQLite test harnesses)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import BigInteger, Boolean, Float, ForeignKey, Index, Integer, String, Text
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
    __table_args__ = (
        Index("ix_vision_jobs_claim", "status", "priority", "available_at_ms", "created_at_ms"),
    )

    job_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    home_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    camera_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    job_type: Mapped[str] = mapped_column(String(48), nullable=False)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=10)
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
    pipeline_version: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    reprocess_run_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    created_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)


class ContactRow(Base):
    """Ordered escalation contact per home (fall/down incidents bypass quiet hours)."""

    __tablename__ = "contacts"
    __table_args__ = (Index("ix_contacts_home_order", "home_id", "priority_order"),)

    contact_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    home_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("homes.home_id", ondelete="CASCADE"), nullable=False, index=True
    )
    org_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="family_default", index=True
    )
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    phone_e164: Mapped[str | None] = mapped_column(String(32), nullable=True)
    email: Mapped[str | None] = mapped_column(String(256), nullable=True)
    push_subscription_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    priority_order: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    channels_json: Mapped[str] = mapped_column(
        Text, nullable=False, default='["push", "sms", "voice"]'
    )
    quiet_hours_start_local: Mapped[str | None] = mapped_column(String(8), nullable=True)
    quiet_hours_end_local: Mapped[str | None] = mapped_column(String(8), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    updated_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)


class IncidentRow(Base):
    """Cluster-idempotent safety incident with face-blurred frames and escalation state."""

    __tablename__ = "incidents"
    __table_args__ = (
        Index("ix_incidents_home_status", "home_id", "status"),
        Index("ix_incidents_next_esc", "status", "next_escalation_at_ms"),
    )

    incident_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    org_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="family_default", index=True
    )
    home_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("homes.home_id", ondelete="CASCADE"), nullable=False, index=True
    )
    camera_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    room_name: Mapped[str] = mapped_column(String(128), nullable=False)
    cluster_key: Mapped[str] = mapped_column(String(192), nullable=False, index=True)
    down_tier: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="OPEN")
    resident_display_name: Mapped[str] = mapped_column(
        String(128), nullable=False, default="Resident"
    )
    resident_phone_e164: Mapped[str | None] = mapped_column(String(32), nullable=True)
    stood_back_up_at_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    ack_action: Mapped[str | None] = mapped_column(String(32), nullable=True)
    acked_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    acked_channel: Mapped[str | None] = mapped_column(String(32), nullable=True)
    acked_at_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    blurred_frames_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    details_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    escalation_step_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_escalation_at_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    retention_expires_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    created_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    updated_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)


class EscalationAttemptRow(Base):
    """Per-channel notification dispatch and Twilio delivery-receipt tracking."""

    __tablename__ = "escalation_attempts"
    __table_args__ = (
        Index("ix_escalation_incident", "incident_id", "sent_at_ms"),
        Index("ix_escalation_provider_sid", "provider_message_sid"),
    )

    attempt_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    incident_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("incidents.incident_id", ondelete="CASCADE"), nullable=False
    )
    contact_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("contacts.contact_id", ondelete="CASCADE"), nullable=False
    )
    cycle_number: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    channel: Mapped[str] = mapped_column(String(24), nullable=False)
    provider_message_sid: Mapped[str | None] = mapped_column(String(128), nullable=True)
    delivery_status: Mapped[str] = mapped_column(String(32), nullable=False, default="SENT")
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    sent_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    updated_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)


class MediaAuditLogRow(Base):
    """Privacy audit log tracking every view/action on incident frames (§7)."""

    __tablename__ = "media_audit_logs"
    __table_args__ = (Index("ix_media_audit_incident", "incident_id", "viewed_at_ms"),)

    audit_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    incident_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("incidents.incident_id", ondelete="CASCADE"), nullable=False
    )
    home_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    actor: Mapped[str] = mapped_column(String(128), nullable=False)
    action: Mapped[str] = mapped_column(String(48), nullable=False)
    channel: Mapped[str] = mapped_column(String(32), nullable=False)
    viewed_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)


class FalseAlarmSampleRow(Base):
    """Labeled negative samples written directly from `False alarm` acks (§6 & §8)."""

    __tablename__ = "false_alarm_samples"

    sample_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    incident_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("incidents.incident_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    home_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    camera_id: Mapped[str] = mapped_column(String(128), nullable=False)
    room_name: Mapped[str] = mapped_column(String(128), nullable=False)
    down_tier: Mapped[str] = mapped_column(String(32), nullable=False)
    label: Mapped[str] = mapped_column(String(32), nullable=False, default="false_alarm")
    blurred_frame_b64: Mapped[str | None] = mapped_column(Text, nullable=True)
    details_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    exported_to_eval: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)


class DeadManHeartbeatRow(Base):
    """Pipeline liveness & external dead-man watchdog ping status."""

    __tablename__ = "deadman_heartbeats"

    service_name: Mapped[str] = mapped_column(String(64), primary_key=True)
    last_heartbeat_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    external_ping_ok: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_external_ping_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    details_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")


class HomeStateRow(Base):
    """Persisted home-level occupancy & routine timestamps driving Phase 3 scheduler rules."""

    __tablename__ = "home_states"

    home_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("homes.home_id", ondelete="CASCADE"), primary_key=True
    )
    occupancy_state: Mapped[str] = mapped_column(
        String(24), nullable=False, default="HOME_OCCUPIED"
    )
    state_since_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    manual_away_until_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    last_known_camera_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    last_known_room: Mapped[str | None] = mapped_column(String(128), nullable=True)
    last_human_activity_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    bathroom_entered_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    bathroom_camera_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    bed_exited_night_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    in_bed_currently: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    last_webhook_received_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    updated_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)


class CaregiverScheduleRow(Base):
    """Expected caregiver visit schedule (e.g., Mon/Wed/Fri 09:00-11:00 local)."""

    __tablename__ = "caregiver_schedules"

    schedule_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    home_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("homes.home_id", ondelete="CASCADE"), nullable=False, index=True
    )
    label: Mapped[str] = mapped_column(String(128), nullable=False)
    # ISO weekdays 0=Mon .. 6=Sun stored as JSON list
    days_of_week_json: Mapped[str] = mapped_column(Text, nullable=False, default="[0, 2, 4]")
    start_local_hhmm: Mapped[str] = mapped_column(String(8), nullable=False)
    end_local_hhmm: Mapped[str] = mapped_column(String(8), nullable=False)
    late_grace_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=20)
    min_duration_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=60)
    alert_on_late_or_missed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    updated_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)


class CaregiverVisitRow(Base):
    """Strictly non-biometric caregiver visit log (arrival, departure, duration — zero face ID)."""

    __tablename__ = "caregiver_visits"
    __table_args__ = (Index("ix_visits_home_arrived", "home_id", "arrived_at_ms"),)

    visit_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    home_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("homes.home_id", ondelete="CASCADE"), nullable=False, index=True
    )
    schedule_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("caregiver_schedules.schedule_id", ondelete="SET NULL"),
        nullable=True,
    )
    arrived_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    departed_at_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    peak_concurrent_persons: Mapped[int] = mapped_column(Integer, nullable=False, default=2)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="ACTIVE")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    updated_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)


class ActivityAlertRow(Base):
    """Idempotent ledger of missing-activity, device-offline, and caregiver-schedule alerts."""

    __tablename__ = "activity_alerts"
    __table_args__ = (
        Index("ix_activity_alerts_home_sent", "home_id", "sent_at_ms"),
        Index("ux_activity_alerts_dedupe_key", "dedupe_key", unique=True),
    )

    alert_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    home_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("homes.home_id", ondelete="CASCADE"), nullable=False, index=True
    )
    rule_type: Mapped[str] = mapped_column(String(48), nullable=False, index=True)
    dedupe_key: Mapped[str] = mapped_column(String(192), nullable=False)
    severity: Mapped[str] = mapped_column(String(24), nullable=False, default="WARNING")
    message: Mapped[str] = mapped_column(Text, nullable=False)
    details_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    sent_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)


class DailyDigestRow(Base):
    """Plain-language daily summary stored per home and local date.

    ``sent_at_ms`` is the last time the summary text was refreshed. Today's row is
    rewritten as activity arrives. ``notified_at_ms`` stays empty until the single
    nightly notification for that local date goes out. Past dates are left as history.
    """

    __tablename__ = "daily_digests"
    __table_args__ = (Index("ux_daily_digest_home_date", "home_id", "local_date", unique=True),)

    digest_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    home_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("homes.home_id", ondelete="CASCADE"), nullable=False, index=True
    )
    local_date: Mapped[str] = mapped_column(String(16), nullable=False)
    summary_text: Mapped[str] = mapped_column(Text, nullable=False)
    metrics_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    delivered_channels_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    pipeline_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reprocess_run_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sent_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    notified_at_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class HomeAccessTokenRow(Base):
    """Scoped per-home or per-org bearer token for strict multi-tenant API isolation."""

    __tablename__ = "home_access_tokens"
    __table_args__ = (
        Index("ux_home_access_tokens_hash", "token_hash_sha256", unique=True),
        Index("ix_home_access_tokens_scope", "org_id", "home_id"),
    )

    token_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    home_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("homes.home_id", ondelete="CASCADE"), nullable=True, index=True
    )
    org_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="family_default", index=True
    )
    role: Mapped[str] = mapped_column(String(24), nullable=False, default="family_admin")
    label: Mapped[str] = mapped_column(String(128), nullable=False)
    token_prefix: Mapped[str] = mapped_column(String(24), nullable=False)
    token_hash_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    revoked_at_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    last_used_at_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)


class HomeEntitlementRow(Base):
    """Dual-mode billing & subscription entitlement per home (ADR-004 SubscriptionGate)."""

    __tablename__ = "home_entitlements"

    home_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("homes.home_id", ondelete="CASCADE"), primary_key=True
    )
    org_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="family_default", index=True
    )
    billing_provider: Mapped[str] = mapped_column(
        String(32), nullable=False, default="standalone_stripe"
    )
    plan_tier: Mapped[str] = mapped_column(String(32), nullable=False, default="trial")
    entitlement_status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="TRIALING", index=True
    )
    external_subscription_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    max_cameras: Mapped[int] = mapped_column(Integer, nullable=False, default=8)
    monthly_price_cents: Mapped[int] = mapped_column(Integer, nullable=False, default=1499)
    trial_ends_at_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    current_period_end_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    updated_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)


class UsageTelemetryRow(Base):
    """Per-home monthly compute, RTSPS egress, SMS, voice, and VLM COGS metering."""

    __tablename__ = "usage_telemetry"
    __table_args__ = (
        Index("ux_usage_telemetry_home_month", "home_id", "billing_month", unique=True),
    )

    usage_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    home_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("homes.home_id", ondelete="CASCADE"), nullable=False, index=True
    )
    org_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="family_default", index=True
    )
    billing_month: Mapped[str] = mapped_column(String(10), nullable=False)
    inference_frames: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    inference_cpu_ms: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    rtsps_egress_mb: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    snapshot_fetches: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sms_segments: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    voice_minutes: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    vlm_calls: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)


class ConsentRecordRow(Base):
    """Immutable resident consent, caregiver notice, privacy policy, and ToS acknowledgement log."""

    __tablename__ = "consent_records"
    __table_args__ = (Index("ix_consent_home_type", "home_id", "consent_type"),)

    consent_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    home_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("homes.home_id", ondelete="CASCADE"), nullable=False, index=True
    )
    consent_type: Mapped[str] = mapped_column(String(32), nullable=False)
    policy_version: Mapped[str] = mapped_column(String(32), nullable=False)
    accepted_by: Mapped[str] = mapped_column(String(128), nullable=False)
    accepted_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    revoked_at_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class CameraLiveFrameRow(Base):
    """Single-slot ephemeral face-blurred pose-overlay preview per camera (1h TTL, tenant-scoped)."""

    __tablename__ = "camera_live_frames"
    __table_args__ = (
        Index("ix_camera_live_frames_home", "home_id", "updated_at_ms"),
        Index("ix_camera_live_frames_expires", "expires_at_ms"),
    )

    camera_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("cameras.camera_id", ondelete="CASCADE"), primary_key=True
    )
    home_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("homes.home_id", ondelete="CASCADE"), nullable=False
    )
    camera_state: Mapped[str] = mapped_column(String(24), nullable=False, default="IDLE")
    person_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    inference_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    source_kind: Mapped[str] = mapped_column(String(32), nullable=False, default="snapshot")
    overlay_jpeg_b64: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    expires_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)


class AnalyzedMediaChunkRow(Base):
    """Durable ledger marking every incoming Ring clip, RTSPS burst, snapshot, or live capture as analyzed."""

    __tablename__ = "analyzed_media_chunks"
    __table_args__ = (
        Index("ux_analyzed_chunks_external_key", "external_chunk_key", unique=True),
        Index("ix_analyzed_chunks_home_created", "home_id", "created_at_ms"),
    )

    chunk_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    home_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("homes.home_id", ondelete="CASCADE"), nullable=False, index=True
    )
    camera_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    job_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    external_chunk_key: Mapped[str] = mapped_column(String(192), nullable=False)
    source_kind: Mapped[str] = mapped_column(String(32), nullable=False, default="ring_clip")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="PENDING", index=True)
    chunk_started_at_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    chunk_ended_at_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    frames_analyzed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    frames_with_person: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    persons_detected_max: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    avg_inference_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    final_camera_state: Mapped[str] = mapped_column(String(24), nullable=False, default="IDLE")
    incident_triggered: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    detection_summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    events_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    pipeline_version: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    reprocess_run_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reprocessed_at_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    analyzed_at_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class UserAccountRow(Base):
    """Pre-registered user account matched by verified Google/Apple OIDC email or subject ID.

    Public self-signup is disabled by default (`HEARTHGUARD_OAUTH_ALLOW_SIGNUP=false`):
    only existing enabled users in this table can sign in via Google or Apple.
    """

    __tablename__ = "users"
    __table_args__ = (
        Index("ux_users_email", "email", unique=True),
        Index("ix_users_google_sub", "google_sub"),
        Index("ix_users_apple_sub", "apple_sub"),
        Index("ix_users_home_id", "home_id"),
    )

    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    email: Mapped[str] = mapped_column(String(256), nullable=False)
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    role: Mapped[str] = mapped_column(String(24), nullable=False, default="family_admin")
    org_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="family_default", index=True
    )
    home_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("homes.home_id", ondelete="SET NULL"), nullable=True
    )
    google_sub: Mapped[str | None] = mapped_column(String(128), nullable=True)
    apple_sub: Mapped[str | None] = mapped_column(String(128), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_login_at_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    last_login_provider: Mapped[str | None] = mapped_column(String(24), nullable=True)
    created_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    updated_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)


class ReprocessRunRow(Base):
    """Owner-initiated platform reprocessing run (Dry-Run Diff -> Promote or Direct Commit)."""

    __tablename__ = "reprocess_runs"
    __table_args__ = (Index("ix_reprocess_runs_status_created", "status", "created_at_ms"),)

    run_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    initiated_by_email: Mapped[str] = mapped_column(String(256), nullable=False)
    mode: Mapped[str] = mapped_column(String(32), nullable=False, default="full_vision")
    apply_mode: Mapped[str] = mapped_column(String(24), nullable=False, default="dry_run")
    target_scope: Mapped[str] = mapped_column(String(24), nullable=False, default="all_homes")
    target_home_ids_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    date_start: Mapped[str] = mapped_column(String(16), nullable=False)
    date_end: Mapped[str] = mapped_column(String(16), nullable=False)
    respect_vlm_opt_in: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    target_vision_version: Mapped[str] = mapped_column(String(64), nullable=False)
    target_summary_version: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="QUEUED", index=True)
    items_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    items_done: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    items_failed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    clips_found: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    clips_processed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    clips_skipped_no_media: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    frames_analyzed: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    inference_cpu_ms: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    egress_mb: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    vlm_calls: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    summary_diff_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    started_at_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    completed_at_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    promoted_at_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class ReprocessRunItemRow(Base):
    """Per-(home, local_date) work item and staged Dry-Run diff for a ReprocessRunRow."""

    __tablename__ = "reprocess_run_items"
    __table_args__ = (
        Index("ix_reprocess_items_run_status", "run_id", "status"),
        Index("ix_reprocess_items_home_date", "home_id", "local_date"),
    )

    item_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("reprocess_runs.run_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    home_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("homes.home_id", ondelete="CASCADE"), nullable=False, index=True
    )
    local_date: Mapped[str] = mapped_column(String(16), nullable=False)
    window_start_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    window_end_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="PENDING")
    clips_found: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    clips_processed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    clips_skipped_no_media: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    frames_analyzed: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    inference_cpu_ms: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    egress_mb: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    vlm_calls: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    vlm_opted_in: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    before_metrics_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    after_metrics_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    diff_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    staged_payload_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    completed_at_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    promoted_at_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


def row_to_dict(row: Base) -> dict[str, Any]:
    """Utility serializer for structured logging and diagnostics (never log raw tokens)."""
    return {c.name: getattr(row, c.name) for c in row.__table__.columns}

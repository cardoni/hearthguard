"""Phase 1 initial schema: homes, ring_accounts, cameras, webhook_dedupe, vision_jobs, telemetry_events."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0001_phase1_initial"
down_revision: str | None = None
branch_labels: tuple[str, ...] | None = None
depends_on: tuple[str, ...] | None = None


def upgrade() -> None:
    op.create_table(
        "homes",
        sa.Column("home_id", sa.String(64), primary_key=True),
        sa.Column("org_id", sa.String(64), nullable=False, server_default="family_default"),
        sa.Column("display_name", sa.String(128), nullable=False),
        sa.Column("timezone", sa.String(64), nullable=False, server_default="America/Los_Angeles"),
        sa.Column("blur_faces_default", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("incident_retention_days", sa.Integer(), nullable=False, server_default="30"),
        sa.Column("thresholds_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("created_at_ms", sa.BigInteger(), nullable=False),
        sa.Column("updated_at_ms", sa.BigInteger(), nullable=False),
    )
    op.create_index("ix_homes_org_id", "homes", ["org_id"])

    op.create_table(
        "ring_accounts",
        sa.Column("ring_account_id", sa.String(128), primary_key=True),
        sa.Column(
            "home_id",
            sa.String(64),
            sa.ForeignKey("homes.home_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("org_id", sa.String(64), nullable=False, server_default="family_default"),
        sa.Column(
            "linking_mode", sa.String(32), nullable=False, server_default="partner_initiated_pkce"
        ),
        sa.Column("auth_status", sa.String(24), nullable=False, server_default="ACTIVE"),
        sa.Column("access_token_enc", sa.Text(), nullable=False),
        sa.Column("refresh_token_enc", sa.Text(), nullable=False),
        sa.Column("token_kid", sa.String(32), nullable=False),
        sa.Column("token_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("expires_at_ms", sa.BigInteger(), nullable=False),
        sa.Column("scopes_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("last_refresh_at_ms", sa.BigInteger(), nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at_ms", sa.BigInteger(), nullable=False),
        sa.Column("updated_at_ms", sa.BigInteger(), nullable=False),
    )
    op.create_index("ix_ring_accounts_home_id", "ring_accounts", ["home_id"])
    op.create_index("ix_ring_accounts_auth_status", "ring_accounts", ["auth_status"])
    op.create_index("ix_ring_accounts_expires_at_ms", "ring_accounts", ["expires_at_ms"])

    op.create_table(
        "cameras",
        sa.Column("camera_id", sa.String(128), primary_key=True),
        sa.Column(
            "home_id",
            sa.String(64),
            sa.ForeignKey("homes.home_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "ring_account_id",
            sa.String(128),
            sa.ForeignKey("ring_accounts.ring_account_id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("org_id", sa.String(64), nullable=False, server_default="family_default"),
        sa.Column("room_name", sa.String(128), nullable=False),
        sa.Column("provider", sa.String(32), nullable=False, server_default="ring_partner"),
        sa.Column("power_source", sa.String(24), nullable=False, server_default="unknown"),
        sa.Column("online_status", sa.String(24), nullable=False, server_default="online"),
        sa.Column("has_active_plan", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("motion_events_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "recording_access_enabled", sa.Boolean(), nullable=False, server_default=sa.true()
        ),
        sa.Column("component_ids_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("zones_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("thresholds_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("warnings_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("last_seen_at_ms", sa.BigInteger(), nullable=True),
        sa.Column("created_at_ms", sa.BigInteger(), nullable=False),
        sa.Column("updated_at_ms", sa.BigInteger(), nullable=False),
    )
    op.create_index("ix_cameras_home_id", "cameras", ["home_id"])

    op.create_table(
        "webhook_dedupe",
        sa.Column("request_id", sa.String(128), primary_key=True),
        sa.Column("provider", sa.String(32), nullable=False, server_default="ring_partner"),
        sa.Column("event_type", sa.String(64), nullable=False),
        sa.Column("camera_id", sa.String(128), nullable=True),
        sa.Column("received_at_ms", sa.BigInteger(), nullable=False),
    )
    op.create_index("ix_webhook_dedupe_received_at_ms", "webhook_dedupe", ["received_at_ms"])

    op.create_table(
        "vision_jobs",
        sa.Column("job_id", sa.String(64), primary_key=True),
        sa.Column("home_id", sa.String(64), nullable=False),
        sa.Column("camera_id", sa.String(128), nullable=False),
        sa.Column("job_type", sa.String(48), nullable=False),
        sa.Column("payload_json", sa.Text(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="PENDING"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="5"),
        sa.Column("available_at_ms", sa.BigInteger(), nullable=False),
        sa.Column("locked_by", sa.String(96), nullable=True),
        sa.Column("locked_at_ms", sa.BigInteger(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at_ms", sa.BigInteger(), nullable=False),
        sa.Column("completed_at_ms", sa.BigInteger(), nullable=True),
    )
    op.create_index(
        "ix_vision_jobs_claim",
        "vision_jobs",
        ["status", "available_at_ms", "created_at_ms"],
    )

    op.create_table(
        "telemetry_events",
        sa.Column("event_id", sa.String(64), primary_key=True),
        sa.Column("org_id", sa.String(64), nullable=False, server_default="family_default"),
        sa.Column("home_id", sa.String(64), nullable=False),
        sa.Column("camera_id", sa.String(128), nullable=False),
        sa.Column("room_name", sa.String(128), nullable=False),
        sa.Column("event_type", sa.String(48), nullable=False),
        sa.Column("camera_state", sa.String(24), nullable=False),
        sa.Column("down_tier", sa.String(32), nullable=False, server_default="NONE"),
        sa.Column("timestamp_ms", sa.BigInteger(), nullable=False),
        sa.Column("payload_json", sa.Text(), nullable=False),
        sa.Column("created_at_ms", sa.BigInteger(), nullable=False),
    )
    op.create_index("ix_telemetry_home_ts", "telemetry_events", ["home_id", "timestamp_ms"])


def downgrade() -> None:
    op.drop_table("telemetry_events")
    op.drop_table("vision_jobs")
    op.drop_table("webhook_dedupe")
    op.drop_table("cameras")
    op.drop_table("ring_accounts")
    op.drop_table("homes")

"""Phase 2 schema: contacts, incidents, escalation_attempts, media_audit_logs, false_alarm_samples, deadman_heartbeats."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0002_phase2_incidents"
down_revision: str | None = "0001_phase1_initial"
branch_labels: tuple[str, ...] | None = None
depends_on: tuple[str, ...] | None = None


def upgrade() -> None:
    op.create_table(
        "contacts",
        sa.Column("contact_id", sa.String(64), primary_key=True),
        sa.Column(
            "home_id",
            sa.String(64),
            sa.ForeignKey("homes.home_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("org_id", sa.String(64), nullable=False, server_default="family_default"),
        sa.Column("display_name", sa.String(128), nullable=False),
        sa.Column("phone_e164", sa.String(32), nullable=True),
        sa.Column("email", sa.String(256), nullable=True),
        sa.Column("push_subscription_json", sa.Text(), nullable=True),
        sa.Column("priority_order", sa.Integer(), nullable=False, server_default="1"),
        sa.Column(
            "channels_json", sa.Text(), nullable=False, server_default='["push", "sms", "voice"]'
        ),
        sa.Column("quiet_hours_start_local", sa.String(8), nullable=True),
        sa.Column("quiet_hours_end_local", sa.String(8), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at_ms", sa.BigInteger(), nullable=False),
        sa.Column("updated_at_ms", sa.BigInteger(), nullable=False),
    )
    op.create_index("ix_contacts_home_order", "contacts", ["home_id", "priority_order"])

    op.create_table(
        "incidents",
        sa.Column("incident_id", sa.String(64), primary_key=True),
        sa.Column("org_id", sa.String(64), nullable=False, server_default="family_default"),
        sa.Column(
            "home_id",
            sa.String(64),
            sa.ForeignKey("homes.home_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("camera_id", sa.String(128), nullable=False),
        sa.Column("room_name", sa.String(128), nullable=False),
        sa.Column("cluster_key", sa.String(192), nullable=False),
        sa.Column("down_tier", sa.String(32), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="OPEN"),
        sa.Column(
            "resident_display_name", sa.String(128), nullable=False, server_default="Resident"
        ),
        sa.Column("resident_phone_e164", sa.String(32), nullable=True),
        sa.Column("stood_back_up_at_ms", sa.BigInteger(), nullable=True),
        sa.Column("ack_action", sa.String(32), nullable=True),
        sa.Column("acked_by", sa.String(128), nullable=True),
        sa.Column("acked_channel", sa.String(32), nullable=True),
        sa.Column("acked_at_ms", sa.BigInteger(), nullable=True),
        sa.Column("blurred_frames_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("details_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("escalation_step_index", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_escalation_at_ms", sa.BigInteger(), nullable=True),
        sa.Column("retention_expires_at_ms", sa.BigInteger(), nullable=False),
        sa.Column("created_at_ms", sa.BigInteger(), nullable=False),
        sa.Column("updated_at_ms", sa.BigInteger(), nullable=False),
    )
    op.create_index("ix_incidents_home_status", "incidents", ["home_id", "status"])
    op.create_index("ix_incidents_next_esc", "incidents", ["status", "next_escalation_at_ms"])
    op.create_index("ix_incidents_cluster_key", "incidents", ["cluster_key"])

    op.create_table(
        "escalation_attempts",
        sa.Column("attempt_id", sa.String(64), primary_key=True),
        sa.Column(
            "incident_id",
            sa.String(64),
            sa.ForeignKey("incidents.incident_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "contact_id",
            sa.String(64),
            sa.ForeignKey("contacts.contact_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("cycle_number", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("channel", sa.String(24), nullable=False),
        sa.Column("provider_message_sid", sa.String(128), nullable=True),
        sa.Column("delivery_status", sa.String(32), nullable=False, server_default="SENT"),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("sent_at_ms", sa.BigInteger(), nullable=False),
        sa.Column("updated_at_ms", sa.BigInteger(), nullable=False),
    )
    op.create_index("ix_escalation_incident", "escalation_attempts", ["incident_id", "sent_at_ms"])
    op.create_index("ix_escalation_provider_sid", "escalation_attempts", ["provider_message_sid"])

    op.create_table(
        "media_audit_logs",
        sa.Column("audit_id", sa.String(64), primary_key=True),
        sa.Column(
            "incident_id",
            sa.String(64),
            sa.ForeignKey("incidents.incident_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("home_id", sa.String(64), nullable=False),
        sa.Column("actor", sa.String(128), nullable=False),
        sa.Column("action", sa.String(48), nullable=False),
        sa.Column("channel", sa.String(32), nullable=False),
        sa.Column("viewed_at_ms", sa.BigInteger(), nullable=False),
    )
    op.create_index("ix_media_audit_incident", "media_audit_logs", ["incident_id", "viewed_at_ms"])

    op.create_table(
        "false_alarm_samples",
        sa.Column("sample_id", sa.String(64), primary_key=True),
        sa.Column(
            "incident_id",
            sa.String(64),
            sa.ForeignKey("incidents.incident_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("home_id", sa.String(64), nullable=False),
        sa.Column("camera_id", sa.String(128), nullable=False),
        sa.Column("room_name", sa.String(128), nullable=False),
        sa.Column("down_tier", sa.String(32), nullable=False),
        sa.Column("label", sa.String(32), nullable=False, server_default="false_alarm"),
        sa.Column("blurred_frame_b64", sa.Text(), nullable=True),
        sa.Column("details_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("exported_to_eval", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at_ms", sa.BigInteger(), nullable=False),
    )
    op.create_index("ix_false_alarm_incident", "false_alarm_samples", ["incident_id"])

    op.create_table(
        "deadman_heartbeats",
        sa.Column("service_name", sa.String(64), primary_key=True),
        sa.Column("last_heartbeat_ms", sa.BigInteger(), nullable=False),
        sa.Column("external_ping_ok", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("last_external_ping_ms", sa.BigInteger(), nullable=True),
        sa.Column("details_json", sa.Text(), nullable=False, server_default="{}"),
    )


def downgrade() -> None:
    op.drop_table("deadman_heartbeats")
    op.drop_table("false_alarm_samples")
    op.drop_table("media_audit_logs")
    op.drop_table("escalation_attempts")
    op.drop_table("incidents")
    op.drop_table("contacts")

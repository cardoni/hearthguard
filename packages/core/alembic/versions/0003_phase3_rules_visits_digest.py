"""Phase 3 schema: home_states, caregiver_schedules, caregiver_visits, activity_alerts, daily_digests."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0003_phase3_rules_visits_digest"
down_revision: str | None = "0002_phase2_incidents"
branch_labels: tuple[str, ...] | None = None
depends_on: tuple[str, ...] | None = None


def upgrade() -> None:
    op.create_table(
        "home_states",
        sa.Column(
            "home_id",
            sa.String(64),
            sa.ForeignKey("homes.home_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("occupancy_state", sa.String(24), nullable=False, server_default="HOME_OCCUPIED"),
        sa.Column("state_since_ms", sa.BigInteger(), nullable=False),
        sa.Column("manual_away_until_ms", sa.BigInteger(), nullable=True),
        sa.Column("last_known_camera_id", sa.String(128), nullable=True),
        sa.Column("last_known_room", sa.String(128), nullable=True),
        sa.Column("last_human_activity_ms", sa.BigInteger(), nullable=True),
        sa.Column("bathroom_entered_ms", sa.BigInteger(), nullable=True),
        sa.Column("bathroom_camera_id", sa.String(128), nullable=True),
        sa.Column("bed_exited_night_ms", sa.BigInteger(), nullable=True),
        sa.Column("in_bed_currently", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("last_webhook_received_ms", sa.BigInteger(), nullable=True),
        sa.Column("updated_at_ms", sa.BigInteger(), nullable=False),
    )

    op.create_table(
        "caregiver_schedules",
        sa.Column("schedule_id", sa.String(64), primary_key=True),
        sa.Column(
            "home_id",
            sa.String(64),
            sa.ForeignKey("homes.home_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("label", sa.String(128), nullable=False),
        sa.Column("days_of_week_json", sa.Text(), nullable=False, server_default="[0, 2, 4]"),
        sa.Column("start_local_hhmm", sa.String(8), nullable=False),
        sa.Column("end_local_hhmm", sa.String(8), nullable=False),
        sa.Column("late_grace_minutes", sa.Integer(), nullable=False, server_default="20"),
        sa.Column("min_duration_minutes", sa.Integer(), nullable=False, server_default="60"),
        sa.Column(
            "alert_on_late_or_missed", sa.Boolean(), nullable=False, server_default=sa.true()
        ),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at_ms", sa.BigInteger(), nullable=False),
        sa.Column("updated_at_ms", sa.BigInteger(), nullable=False),
    )
    op.create_index("ix_caregiver_schedules_home_id", "caregiver_schedules", ["home_id"])

    op.create_table(
        "caregiver_visits",
        sa.Column("visit_id", sa.String(64), primary_key=True),
        sa.Column(
            "home_id",
            sa.String(64),
            sa.ForeignKey("homes.home_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "schedule_id",
            sa.String(64),
            sa.ForeignKey("caregiver_schedules.schedule_id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("arrived_at_ms", sa.BigInteger(), nullable=False),
        sa.Column("departed_at_ms", sa.BigInteger(), nullable=True),
        sa.Column("peak_concurrent_persons", sa.Integer(), nullable=False, server_default="2"),
        sa.Column("status", sa.String(24), nullable=False, server_default="ACTIVE"),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at_ms", sa.BigInteger(), nullable=False),
        sa.Column("updated_at_ms", sa.BigInteger(), nullable=False),
    )
    op.create_index("ix_visits_home_arrived", "caregiver_visits", ["home_id", "arrived_at_ms"])

    op.create_table(
        "activity_alerts",
        sa.Column("alert_id", sa.String(64), primary_key=True),
        sa.Column(
            "home_id",
            sa.String(64),
            sa.ForeignKey("homes.home_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("rule_type", sa.String(48), nullable=False),
        sa.Column("dedupe_key", sa.String(192), nullable=False),
        sa.Column("severity", sa.String(24), nullable=False, server_default="WARNING"),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("details_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("sent_at_ms", sa.BigInteger(), nullable=False),
    )
    op.create_index("ix_activity_alerts_home_sent", "activity_alerts", ["home_id", "sent_at_ms"])
    op.create_index("ux_activity_alerts_dedupe_key", "activity_alerts", ["dedupe_key"], unique=True)

    op.create_table(
        "daily_digests",
        sa.Column("digest_id", sa.String(64), primary_key=True),
        sa.Column(
            "home_id",
            sa.String(64),
            sa.ForeignKey("homes.home_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("local_date", sa.String(16), nullable=False),
        sa.Column("summary_text", sa.Text(), nullable=False),
        sa.Column("metrics_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("delivered_channels_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("sent_at_ms", sa.BigInteger(), nullable=False),
    )
    op.create_index(
        "ux_daily_digest_home_date", "daily_digests", ["home_id", "local_date"], unique=True
    )


def downgrade() -> None:
    op.drop_table("daily_digests")
    op.drop_table("activity_alerts")
    op.drop_table("caregiver_visits")
    op.drop_table("caregiver_schedules")
    op.drop_table("home_states")

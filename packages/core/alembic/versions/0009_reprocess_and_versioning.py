"""Add pipeline versioning, job priority, and system-wide reprocessing tables."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0009_reprocess_and_versioning"
down_revision: str | None = "0008_user_accounts"
branch_labels: tuple[str, ...] | None = None
depends_on: tuple[str, ...] | None = None


def upgrade() -> None:
    op.add_column(
        "vision_jobs",
        sa.Column("priority", sa.Integer(), nullable=False, server_default="10"),
    )
    op.drop_index("ix_vision_jobs_claim", table_name="vision_jobs")
    op.create_index(
        "ix_vision_jobs_claim",
        "vision_jobs",
        ["status", "priority", "available_at_ms", "created_at_ms"],
        unique=False,
    )

    op.add_column(
        "telemetry_events", sa.Column("pipeline_version", sa.String(length=64), nullable=True)
    )
    op.add_column(
        "telemetry_events", sa.Column("reprocess_run_id", sa.String(length=64), nullable=True)
    )
    op.create_index(
        "ix_telemetry_events_pipeline_version",
        "telemetry_events",
        ["pipeline_version"],
        unique=False,
    )
    op.create_index(
        "ix_telemetry_events_reprocess_run_id",
        "telemetry_events",
        ["reprocess_run_id"],
        unique=False,
    )

    op.add_column(
        "daily_digests", sa.Column("pipeline_version", sa.String(length=64), nullable=True)
    )
    op.add_column(
        "daily_digests", sa.Column("reprocess_run_id", sa.String(length=64), nullable=True)
    )

    op.add_column(
        "analyzed_media_chunks",
        sa.Column("pipeline_version", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "analyzed_media_chunks",
        sa.Column("reprocess_run_id", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "analyzed_media_chunks",
        sa.Column("reprocessed_at_ms", sa.BigInteger(), nullable=True),
    )
    op.create_index(
        "ix_analyzed_media_chunks_pipeline_version",
        "analyzed_media_chunks",
        ["pipeline_version"],
        unique=False,
    )

    op.create_table(
        "reprocess_runs",
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("initiated_by_email", sa.String(length=256), nullable=False),
        sa.Column("mode", sa.String(length=32), nullable=False, server_default="full_vision"),
        sa.Column("apply_mode", sa.String(length=24), nullable=False, server_default="dry_run"),
        sa.Column("target_scope", sa.String(length=24), nullable=False, server_default="all_homes"),
        sa.Column("target_home_ids_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("date_start", sa.String(length=16), nullable=False),
        sa.Column("date_end", sa.String(length=16), nullable=False),
        sa.Column("respect_vlm_opt_in", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("target_vision_version", sa.String(length=64), nullable=False),
        sa.Column("target_summary_version", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="QUEUED"),
        sa.Column("items_total", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("items_done", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("items_failed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("clips_found", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("clips_processed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("clips_skipped_no_media", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("frames_analyzed", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("inference_cpu_ms", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("egress_mb", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("vlm_calls", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("summary_diff_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at_ms", sa.BigInteger(), nullable=False),
        sa.Column("started_at_ms", sa.BigInteger(), nullable=True),
        sa.Column("completed_at_ms", sa.BigInteger(), nullable=True),
        sa.Column("promoted_at_ms", sa.BigInteger(), nullable=True),
        sa.PrimaryKeyConstraint("run_id"),
    )
    op.create_index("ix_reprocess_runs_status", "reprocess_runs", ["status"], unique=False)
    op.create_index(
        "ix_reprocess_runs_status_created",
        "reprocess_runs",
        ["status", "created_at_ms"],
        unique=False,
    )

    op.create_table(
        "reprocess_run_items",
        sa.Column("item_id", sa.String(length=64), nullable=False),
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("home_id", sa.String(length=64), nullable=False),
        sa.Column("local_date", sa.String(length=16), nullable=False),
        sa.Column("window_start_ms", sa.BigInteger(), nullable=False),
        sa.Column("window_end_ms", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="PENDING"),
        sa.Column("clips_found", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("clips_processed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("clips_skipped_no_media", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("frames_analyzed", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("inference_cpu_ms", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("egress_mb", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("vlm_calls", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("vlm_opted_in", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("before_metrics_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("after_metrics_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("diff_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("staged_payload_json", sa.Text(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at_ms", sa.BigInteger(), nullable=False),
        sa.Column("completed_at_ms", sa.BigInteger(), nullable=True),
        sa.Column("promoted_at_ms", sa.BigInteger(), nullable=True),
        sa.ForeignKeyConstraint(["run_id"], ["reprocess_runs.run_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["home_id"], ["homes.home_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("item_id"),
    )
    op.create_index(
        "ix_reprocess_run_items_run_id", "reprocess_run_items", ["run_id"], unique=False
    )
    op.create_index(
        "ix_reprocess_run_items_home_id", "reprocess_run_items", ["home_id"], unique=False
    )
    op.create_index(
        "ix_reprocess_items_run_status",
        "reprocess_run_items",
        ["run_id", "status"],
        unique=False,
    )
    op.create_index(
        "ix_reprocess_items_home_date",
        "reprocess_run_items",
        ["home_id", "local_date"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_reprocess_items_home_date", table_name="reprocess_run_items")
    op.drop_index("ix_reprocess_items_run_status", table_name="reprocess_run_items")
    op.drop_index("ix_reprocess_run_items_home_id", table_name="reprocess_run_items")
    op.drop_index("ix_reprocess_run_items_run_id", table_name="reprocess_run_items")
    op.drop_table("reprocess_run_items")

    op.drop_index("ix_reprocess_runs_status_created", table_name="reprocess_runs")
    op.drop_index("ix_reprocess_runs_status", table_name="reprocess_runs")
    op.drop_table("reprocess_runs")

    op.drop_index("ix_analyzed_media_chunks_pipeline_version", table_name="analyzed_media_chunks")
    op.drop_column("analyzed_media_chunks", "reprocessed_at_ms")
    op.drop_column("analyzed_media_chunks", "reprocess_run_id")
    op.drop_column("analyzed_media_chunks", "pipeline_version")

    op.drop_column("daily_digests", "reprocess_run_id")
    op.drop_column("daily_digests", "pipeline_version")

    op.drop_index("ix_telemetry_events_reprocess_run_id", table_name="telemetry_events")
    op.drop_index("ix_telemetry_events_pipeline_version", table_name="telemetry_events")
    op.drop_column("telemetry_events", "reprocess_run_id")
    op.drop_column("telemetry_events", "pipeline_version")

    op.drop_index("ix_vision_jobs_claim", table_name="vision_jobs")
    op.drop_column("vision_jobs", "priority")
    op.create_index(
        "ix_vision_jobs_claim",
        "vision_jobs",
        ["status", "available_at_ms", "created_at_ms"],
        unique=False,
    )

"""Add durable analyzed_media_chunks ledger for Ring clips, RTSPS chunks, and live captures."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0007_analyzed_media_chunks"
down_revision: str | None = "0006_digest_notified_at"
branch_labels: tuple[str, ...] | None = None
depends_on: tuple[str, ...] | None = None


def upgrade() -> None:
    op.create_table(
        "analyzed_media_chunks",
        sa.Column("chunk_id", sa.String(length=64), nullable=False),
        sa.Column("home_id", sa.String(length=64), nullable=False),
        sa.Column("camera_id", sa.String(length=128), nullable=False),
        sa.Column("job_id", sa.String(length=64), nullable=True),
        sa.Column("external_chunk_key", sa.String(length=192), nullable=False),
        sa.Column("source_kind", sa.String(length=32), nullable=False, server_default="ring_clip"),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="PENDING"),
        sa.Column("chunk_started_at_ms", sa.BigInteger(), nullable=True),
        sa.Column("chunk_ended_at_ms", sa.BigInteger(), nullable=True),
        sa.Column("frames_analyzed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("frames_with_person", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("persons_detected_max", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("avg_inference_ms", sa.Float(), nullable=False, server_default="0"),
        sa.Column(
            "final_camera_state", sa.String(length=24), nullable=False, server_default="IDLE"
        ),
        sa.Column(
            "incident_triggered",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column("detection_summary", sa.Text(), nullable=False, server_default=""),
        sa.Column("events_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at_ms", sa.BigInteger(), nullable=False),
        sa.Column("analyzed_at_ms", sa.BigInteger(), nullable=True),
        sa.ForeignKeyConstraint(["home_id"], ["homes.home_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("chunk_id"),
    )
    op.create_index(
        "ux_analyzed_chunks_external_key",
        "analyzed_media_chunks",
        ["external_chunk_key"],
        unique=True,
    )
    op.create_index(
        "ix_analyzed_chunks_home_created",
        "analyzed_media_chunks",
        ["home_id", "created_at_ms"],
        unique=False,
    )
    op.create_index(
        "ix_analyzed_media_chunks_home_id",
        "analyzed_media_chunks",
        ["home_id"],
        unique=False,
    )
    op.create_index(
        "ix_analyzed_media_chunks_camera_id",
        "analyzed_media_chunks",
        ["camera_id"],
        unique=False,
    )
    op.create_index(
        "ix_analyzed_media_chunks_job_id",
        "analyzed_media_chunks",
        ["job_id"],
        unique=False,
    )
    op.create_index(
        "ix_analyzed_media_chunks_status",
        "analyzed_media_chunks",
        ["status"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_analyzed_media_chunks_status", table_name="analyzed_media_chunks")
    op.drop_index("ix_analyzed_media_chunks_job_id", table_name="analyzed_media_chunks")
    op.drop_index("ix_analyzed_media_chunks_camera_id", table_name="analyzed_media_chunks")
    op.drop_index("ix_analyzed_media_chunks_home_id", table_name="analyzed_media_chunks")
    op.drop_index("ix_analyzed_chunks_home_created", table_name="analyzed_media_chunks")
    op.drop_index("ux_analyzed_chunks_external_key", table_name="analyzed_media_chunks")
    op.drop_table("analyzed_media_chunks")

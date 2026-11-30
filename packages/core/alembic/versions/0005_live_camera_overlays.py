"""Ephemeral single-slot face-blurred live camera overlay table (`camera_live_frames`)."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0005_live_camera_overlays"
down_revision: str | None = "0004_phase4_multitenant"
branch_labels: tuple[str, ...] | None = None
depends_on: tuple[str, ...] | None = None


def upgrade() -> None:
    op.create_table(
        "camera_live_frames",
        sa.Column(
            "camera_id",
            sa.String(128),
            sa.ForeignKey("cameras.camera_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "home_id",
            sa.String(64),
            sa.ForeignKey("homes.home_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("camera_state", sa.String(24), nullable=False, server_default="IDLE"),
        sa.Column("person_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("inference_ms", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("source_kind", sa.String(32), nullable=False, server_default="snapshot"),
        sa.Column("overlay_jpeg_b64", sa.Text(), nullable=False),
        sa.Column("updated_at_ms", sa.BigInteger(), nullable=False),
        sa.Column("expires_at_ms", sa.BigInteger(), nullable=False),
    )
    op.create_index(
        "ix_camera_live_frames_home",
        "camera_live_frames",
        ["home_id", "updated_at_ms"],
    )
    op.create_index(
        "ix_camera_live_frames_expires",
        "camera_live_frames",
        ["expires_at_ms"],
    )


def downgrade() -> None:
    op.drop_table("camera_live_frames")

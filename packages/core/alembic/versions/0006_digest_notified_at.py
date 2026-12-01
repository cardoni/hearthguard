"""Track when a daily summary was notified, separate from content refreshes."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0006_digest_notified_at"
down_revision: str | None = "0005_live_camera_overlays"
branch_labels: tuple[str, ...] | None = None
depends_on: tuple[str, ...] | None = None


def upgrade() -> None:
    op.add_column("daily_digests", sa.Column("notified_at_ms", sa.BigInteger(), nullable=True))
    # Rows written before this column existed were inserted after the nightly
    # send ran, including when every channel failed or no contacts existed
    # (delivered_channels_json = '[]'). Mark every existing row as notified so
    # a later refresh does not dispatch that summary again.
    op.execute(
        "UPDATE daily_digests SET notified_at_ms = sent_at_ms WHERE notified_at_ms IS NULL"
    )


def downgrade() -> None:
    op.drop_column("daily_digests", "notified_at_ms")

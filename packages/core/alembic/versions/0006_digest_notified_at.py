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
    # Rows written before this column existed were inserted only when the nightly
    # notification was sent, so backfill them as already notified.
    op.execute(
        "UPDATE daily_digests SET notified_at_ms = sent_at_ms "
        "WHERE notified_at_ms IS NULL AND delivered_channels_json <> '[]'"
    )


def downgrade() -> None:
    op.drop_column("daily_digests", "notified_at_ms")

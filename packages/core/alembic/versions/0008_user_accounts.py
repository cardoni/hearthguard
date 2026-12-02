"""Add users table for Google & Apple OAuth existing-user email matching."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0008_user_accounts"
down_revision: str | None = "0007_analyzed_media_chunks"
branch_labels: tuple[str, ...] | None = None
depends_on: tuple[str, ...] | None = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("email", sa.String(length=256), nullable=False),
        sa.Column("display_name", sa.String(length=128), nullable=False),
        sa.Column("role", sa.String(length=24), nullable=False, server_default="family_admin"),
        sa.Column("org_id", sa.String(length=64), nullable=False, server_default="family_default"),
        sa.Column("home_id", sa.String(length=64), nullable=True),
        sa.Column("google_sub", sa.String(length=128), nullable=True),
        sa.Column("apple_sub", sa.String(length=128), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("last_login_at_ms", sa.BigInteger(), nullable=True),
        sa.Column("last_login_provider", sa.String(length=24), nullable=True),
        sa.Column("created_at_ms", sa.BigInteger(), nullable=False),
        sa.Column("updated_at_ms", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(["home_id"], ["homes.home_id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("user_id"),
    )
    op.create_index("ux_users_email", "users", ["email"], unique=True)
    op.create_index("ix_users_google_sub", "users", ["google_sub"], unique=False)
    op.create_index("ix_users_apple_sub", "users", ["apple_sub"], unique=False)
    op.create_index("ix_users_home_id", "users", ["home_id"], unique=False)
    op.create_index("ix_users_org_id", "users", ["org_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_users_org_id", table_name="users")
    op.drop_index("ix_users_home_id", table_name="users")
    op.drop_index("ix_users_apple_sub", table_name="users")
    op.drop_index("ix_users_google_sub", table_name="users")
    op.drop_index("ux_users_email", table_name="users")
    op.drop_table("users")

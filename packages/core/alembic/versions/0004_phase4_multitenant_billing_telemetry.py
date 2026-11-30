"""Phase 4 schema: home_access_tokens, home_entitlements, usage_telemetry, consent_records."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0004_phase4_multitenant"
down_revision: str | None = "0003_phase3_rules_visits_digest"
branch_labels: tuple[str, ...] | None = None
depends_on: tuple[str, ...] | None = None


def upgrade() -> None:
    op.create_table(
        "home_access_tokens",
        sa.Column("token_id", sa.String(64), primary_key=True),
        sa.Column(
            "home_id",
            sa.String(64),
            sa.ForeignKey("homes.home_id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("org_id", sa.String(64), nullable=False, server_default="family_default"),
        sa.Column("role", sa.String(24), nullable=False, server_default="family_admin"),
        sa.Column("label", sa.String(128), nullable=False),
        sa.Column("token_prefix", sa.String(24), nullable=False),
        sa.Column("token_hash_sha256", sa.String(64), nullable=False),
        sa.Column("expires_at_ms", sa.BigInteger(), nullable=True),
        sa.Column("revoked_at_ms", sa.BigInteger(), nullable=True),
        sa.Column("last_used_at_ms", sa.BigInteger(), nullable=True),
        sa.Column("created_at_ms", sa.BigInteger(), nullable=False),
    )
    op.create_index(
        "ux_home_access_tokens_hash", "home_access_tokens", ["token_hash_sha256"], unique=True
    )
    op.create_index("ix_home_access_tokens_scope", "home_access_tokens", ["org_id", "home_id"])
    op.create_index("ix_home_access_tokens_home_id", "home_access_tokens", ["home_id"])

    op.create_table(
        "home_entitlements",
        sa.Column(
            "home_id",
            sa.String(64),
            sa.ForeignKey("homes.home_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("org_id", sa.String(64), nullable=False, server_default="family_default"),
        sa.Column(
            "billing_provider", sa.String(32), nullable=False, server_default="standalone_stripe"
        ),
        sa.Column("plan_tier", sa.String(32), nullable=False, server_default="trial"),
        sa.Column("entitlement_status", sa.String(24), nullable=False, server_default="TRIALING"),
        sa.Column("external_subscription_id", sa.String(128), nullable=True),
        sa.Column("max_cameras", sa.Integer(), nullable=False, server_default="8"),
        sa.Column("monthly_price_cents", sa.Integer(), nullable=False, server_default="1499"),
        sa.Column("trial_ends_at_ms", sa.BigInteger(), nullable=True),
        sa.Column("current_period_end_ms", sa.BigInteger(), nullable=True),
        sa.Column("created_at_ms", sa.BigInteger(), nullable=False),
        sa.Column("updated_at_ms", sa.BigInteger(), nullable=False),
    )
    op.create_index("ix_home_entitlements_org_id", "home_entitlements", ["org_id"])
    op.create_index("ix_home_entitlements_status", "home_entitlements", ["entitlement_status"])

    op.create_table(
        "usage_telemetry",
        sa.Column("usage_id", sa.String(64), primary_key=True),
        sa.Column(
            "home_id",
            sa.String(64),
            sa.ForeignKey("homes.home_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("org_id", sa.String(64), nullable=False, server_default="family_default"),
        sa.Column("billing_month", sa.String(10), nullable=False),
        sa.Column("inference_frames", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("inference_cpu_ms", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("rtsps_egress_mb", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("snapshot_fetches", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("sms_segments", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("voice_minutes", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("vlm_calls", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("updated_at_ms", sa.BigInteger(), nullable=False),
    )
    op.create_index(
        "ux_usage_telemetry_home_month",
        "usage_telemetry",
        ["home_id", "billing_month"],
        unique=True,
    )
    op.create_index("ix_usage_telemetry_org_id", "usage_telemetry", ["org_id"])

    op.create_table(
        "consent_records",
        sa.Column("consent_id", sa.String(64), primary_key=True),
        sa.Column(
            "home_id",
            sa.String(64),
            sa.ForeignKey("homes.home_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("consent_type", sa.String(32), nullable=False),
        sa.Column("policy_version", sa.String(32), nullable=False),
        sa.Column("accepted_by", sa.String(128), nullable=False),
        sa.Column("accepted_at_ms", sa.BigInteger(), nullable=False),
        sa.Column("revoked_at_ms", sa.BigInteger(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
    )
    op.create_index("ix_consent_home_type", "consent_records", ["home_id", "consent_type"])


def downgrade() -> None:
    op.drop_table("consent_records")
    op.drop_table("usage_telemetry")
    op.drop_table("home_entitlements")
    op.drop_table("home_access_tokens")

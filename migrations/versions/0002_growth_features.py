"""Promotions, referrals, gifts and reminders.

Revision ID: 0002_growth_features
Revises: 0001_initial
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002_growth_features"
down_revision: str | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def timestamps() -> list[sa.Column]:
    return [
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    ]


def upgrade() -> None:
    op.add_column("users", sa.Column("referrer_id", postgresql.UUID(as_uuid=True)))
    op.add_column("users", sa.Column("referral_code", sa.String(20)))
    op.create_foreign_key(
        "fk_users_referrer_id_users",
        "users",
        "users",
        ["referrer_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_users_referrer_id", "users", ["referrer_id"])
    op.create_index("ix_users_referral_code", "users", ["referral_code"], unique=True)

    op.create_table(
        "promo_codes",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("code", sa.String(32), nullable=False),
        sa.Column("discount_percent", sa.Integer(), server_default="0", nullable=False),
        sa.Column("discount_rub_minor", sa.Integer(), server_default="0", nullable=False),
        sa.Column("bonus_days", sa.Integer(), server_default="0", nullable=False),
        sa.Column("max_uses", sa.Integer()),
        sa.Column("per_user_limit", sa.Integer(), server_default="1", nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True)),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column("is_active", sa.Boolean(), server_default=sa.true(), nullable=False),
        *timestamps(),
        sa.UniqueConstraint("code", name="uq_promo_codes_code"),
        sa.CheckConstraint(
            "discount_percent BETWEEN 0 AND 100",
            name="ck_promo_codes_discount_percent",
        ),
        sa.CheckConstraint("bonus_days >= 0", name="ck_promo_codes_bonus_days"),
    )
    op.create_index("ix_promo_codes_code", "promo_codes", ["code"])

    op.create_table(
        "gift_codes",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("code_hash", sa.String(64), nullable=False),
        sa.Column("code_encrypted", sa.Text(), nullable=False),
        sa.Column("purchaser_user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("plan_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("recipient_user_id", postgresql.UUID(as_uuid=True)),
        sa.Column("status", sa.String(16), server_default="PENDING", nullable=False),
        sa.Column("target_expires_at", sa.DateTime(timezone=True)),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("redeemed_at", sa.DateTime(timezone=True)),
        *timestamps(),
        sa.ForeignKeyConstraint(["purchaser_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["recipient_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["plan_id"], ["plans.id"], ondelete="RESTRICT"),
        sa.UniqueConstraint("code_hash", name="uq_gift_codes_code_hash"),
    )
    op.create_index("ix_gift_codes_code_hash", "gift_codes", ["code_hash"])
    op.create_index("ix_gift_codes_purchaser_user_id", "gift_codes", ["purchaser_user_id"])
    op.create_index("ix_gift_codes_recipient_user_id", "gift_codes", ["recipient_user_id"])
    op.create_index("ix_gift_codes_status", "gift_codes", ["status"])
    op.create_index("ix_gift_codes_expires_at", "gift_codes", ["expires_at"])

    op.add_column(
        "payments",
        sa.Column("purpose", sa.String(20), server_default="SUBSCRIPTION", nullable=False),
    )
    op.add_column(
        "payments", sa.Column("discount_minor", sa.Integer(), server_default="0", nullable=False)
    )
    op.add_column(
        "payments", sa.Column("bonus_days", sa.Integer(), server_default="0", nullable=False)
    )
    op.add_column("payments", sa.Column("promo_code_id", postgresql.UUID(as_uuid=True)))
    op.add_column("payments", sa.Column("gift_id", postgresql.UUID(as_uuid=True)))
    op.create_foreign_key(
        "fk_payments_promo_code_id",
        "payments",
        "promo_codes",
        ["promo_code_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "fk_payments_gift_id",
        "payments",
        "gift_codes",
        ["gift_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_index("ix_payments_promo_code_id", "payments", ["promo_code_id"])
    op.create_unique_constraint("uq_payments_gift_id", "payments", ["gift_id"])

    op.create_table(
        "promo_redemptions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("promo_code_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("payment_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("status", sa.String(16), server_default="RESERVED", nullable=False),
        sa.Column("reservation_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("redeemed_at", sa.DateTime(timezone=True)),
        *timestamps(),
        sa.ForeignKeyConstraint(["promo_code_id"], ["promo_codes.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["payment_id"], ["payments.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("payment_id", name="uq_promo_redemptions_payment"),
    )
    op.create_index("ix_promo_redemptions_promo_code_id", "promo_redemptions", ["promo_code_id"])
    op.create_index("ix_promo_redemptions_user_id", "promo_redemptions", ["user_id"])
    op.create_index("ix_promo_redemptions_status", "promo_redemptions", ["status"])
    op.create_index(
        "ix_promo_redemptions_reservation_expires_at",
        "promo_redemptions",
        ["reservation_expires_at"],
    )

    op.create_table(
        "referral_rewards",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("referrer_user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("referred_user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_payment_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("reward_days", sa.Integer(), nullable=False),
        sa.Column("target_expires_at", sa.DateTime(timezone=True)),
        sa.Column("status", sa.String(16), server_default="PENDING", nullable=False),
        sa.Column("fulfilled_at", sa.DateTime(timezone=True)),
        sa.Column("failure_reason", sa.String(512)),
        *timestamps(),
        sa.ForeignKeyConstraint(["referrer_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["referred_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["source_payment_id"], ["payments.id"], ondelete="RESTRICT"),
        sa.UniqueConstraint("referred_user_id", name="uq_referral_reward_referred_user"),
        sa.UniqueConstraint("source_payment_id", name="uq_referral_reward_source_payment"),
    )
    op.create_index(
        "ix_referral_rewards_referrer_user_id", "referral_rewards", ["referrer_user_id"]
    )
    op.create_index(
        "ix_referral_rewards_referred_user_id", "referral_rewards", ["referred_user_id"]
    )
    op.create_index("ix_referral_rewards_status", "referral_rewards", ["status"])

    op.add_column("subscriptions", sa.Column("reminded_3d_at", sa.DateTime(timezone=True)))
    op.add_column("subscriptions", sa.Column("reminded_1d_at", sa.DateTime(timezone=True)))
    op.add_column("subscriptions", sa.Column("expired_notified_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("subscriptions", "expired_notified_at")
    op.drop_column("subscriptions", "reminded_1d_at")
    op.drop_column("subscriptions", "reminded_3d_at")

    op.drop_table("referral_rewards")
    op.drop_table("promo_redemptions")

    op.drop_constraint("uq_payments_gift_id", "payments", type_="unique")
    op.drop_index("ix_payments_promo_code_id", table_name="payments")
    op.drop_constraint("fk_payments_gift_id", "payments", type_="foreignkey")
    op.drop_constraint("fk_payments_promo_code_id", "payments", type_="foreignkey")
    op.drop_column("payments", "gift_id")
    op.drop_column("payments", "promo_code_id")
    op.drop_column("payments", "bonus_days")
    op.drop_column("payments", "discount_minor")
    op.drop_column("payments", "purpose")

    op.drop_table("gift_codes")
    op.drop_table("promo_codes")

    op.drop_index("ix_users_referral_code", table_name="users")
    op.drop_index("ix_users_referrer_id", table_name="users")
    op.drop_constraint("fk_users_referrer_id_users", "users", type_="foreignkey")
    op.drop_column("users", "referral_code")
    op.drop_column("users", "referrer_id")

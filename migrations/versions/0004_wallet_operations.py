"""Wallet, smart renewal and runtime state.

Revision ID: 0004_wallet_operations
Revises: 0003_payment_reconciliation
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004_wallet_operations"
down_revision: str | None = "0003_payment_reconciliation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users", sa.Column("balance_minor", sa.Integer(), server_default="0", nullable=False)
    )
    op.add_column(
        "users",
        sa.Column("auto_renew_enabled", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.add_column("users", sa.Column("auto_renew_plan_id", postgresql.UUID(as_uuid=True)))
    op.add_column("users", sa.Column("cart_plan_id", postgresql.UUID(as_uuid=True)))
    op.add_column("users", sa.Column("auto_renew_notified_at", sa.DateTime(timezone=True)))
    op.add_column(
        "users",
        sa.Column("marketing_opt_in", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.add_column(
        "users",
        sa.Column(
            "last_seen_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_foreign_key(
        "fk_users_auto_renew_plan_id_plans",
        "users",
        "plans",
        ["auto_renew_plan_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "fk_users_cart_plan_id_plans",
        "users",
        "plans",
        ["cart_plan_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_users_auto_renew_plan_id", "users", ["auto_renew_plan_id"])
    op.create_index("ix_users_cart_plan_id", "users", ["cart_plan_id"])

    op.create_table(
        "wallet_transactions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("payment_id", postgresql.UUID(as_uuid=True)),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("amount_minor", sa.Integer(), nullable=False),
        sa.Column("balance_after_minor", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(160), nullable=False),
        sa.Column("description", sa.String(256), server_default="", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["payment_id"], ["payments.id"], ondelete="SET NULL"),
        sa.UniqueConstraint("idempotency_key", name="uq_wallet_transactions_idempotency_key"),
    )
    op.create_index("ix_wallet_transactions_user_id", "wallet_transactions", ["user_id"])
    op.create_index("ix_wallet_transactions_payment_id", "wallet_transactions", ["payment_id"])
    op.create_index("ix_wallet_transactions_created_at", "wallet_transactions", ["created_at"])

    op.create_table(
        "runtime_state",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("maintenance_enabled", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column(
            "maintenance_auto_triggered",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
        sa.Column("maintenance_reason", sa.String(512), server_default="", nullable=False),
        sa.Column("remnawave_failures", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.execute(
        sa.text(
            "INSERT INTO runtime_state "
            "(id, maintenance_enabled, maintenance_auto_triggered, maintenance_reason, "
            "remnawave_failures) VALUES (1, false, false, '', 0)"
        )
    )


def downgrade() -> None:
    op.drop_table("runtime_state")
    op.drop_table("wallet_transactions")
    op.drop_index("ix_users_cart_plan_id", table_name="users")
    op.drop_index("ix_users_auto_renew_plan_id", table_name="users")
    op.drop_constraint("fk_users_cart_plan_id_plans", "users", type_="foreignkey")
    op.drop_constraint("fk_users_auto_renew_plan_id_plans", "users", type_="foreignkey")
    op.drop_column("users", "last_seen_at")
    op.drop_column("users", "marketing_opt_in")
    op.drop_column("users", "auto_renew_notified_at")
    op.drop_column("users", "cart_plan_id")
    op.drop_column("users", "auto_renew_plan_id")
    op.drop_column("users", "auto_renew_enabled")
    op.drop_column("users", "balance_minor")

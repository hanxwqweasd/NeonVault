"""Payment reconciliation and runtime coordination metadata.

Revision ID: 0003_payment_reconciliation
Revises: 0002_growth_features
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_payment_reconciliation"
down_revision: str | None = "0002_growth_features"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "payments",
        sa.Column("provider_checked_at", sa.DateTime(timezone=True)),
    )
    op.create_index(
        "ix_payments_reconciliation",
        "payments",
        ["provider", "status", "provider_checked_at"],
    )
    op.add_column(
        "payments",
        sa.Column("fulfillment_started_at", sa.DateTime(timezone=True)),
    )
    op.add_column(
        "gift_codes",
        sa.Column("redeeming_started_at", sa.DateTime(timezone=True)),
    )
    op.add_column(
        "referral_rewards",
        sa.Column("fulfilling_started_at", sa.DateTime(timezone=True)),
    )


def downgrade() -> None:
    op.drop_column("referral_rewards", "fulfilling_started_at")
    op.drop_column("gift_codes", "redeeming_started_at")
    op.drop_column("payments", "fulfillment_started_at")
    op.drop_index("ix_payments_reconciliation", table_name="payments")
    op.drop_column("payments", "provider_checked_at")

"""Button-first wallet payments and standalone top-ups.

Revision ID: 0005_button_first_payments
Revises: 0004_wallet_operations
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_button_first_payments"
down_revision: str | None = "0004_wallet_operations"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("payments", "plan_id", existing_type=sa.UUID(), nullable=True)
    op.add_column("payments", sa.Column("checkout_expires_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.execute(sa.text("DELETE FROM payments WHERE plan_id IS NULL AND purpose = 'TOPUP'"))
    op.drop_column("payments", "checkout_expires_at")
    op.alter_column("payments", "plan_id", existing_type=sa.UUID(), nullable=False)

"""Add durable reminder delivery leases and retry state.

Revision ID: 0004_reminder_delivery
Revises: 0003_remove_reaction_roles
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0004_reminder_delivery"
down_revision = "0003_remove_reaction_roles"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("reminders", sa.Column("delivery_lease_token", sa.String(), nullable=True))
    op.add_column(
        "reminders", sa.Column("delivery_lease_until", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "reminders", sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "reminders",
        sa.Column("delivery_attempts", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column(
        "reminders",
        sa.Column("delivery_failed", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.create_index("ix_reminders_delivery_lease_until", "reminders", ["delivery_lease_until"])
    op.create_index("ix_reminders_next_attempt_at", "reminders", ["next_attempt_at"])


def downgrade() -> None:
    op.drop_index("ix_reminders_next_attempt_at", table_name="reminders")
    op.drop_index("ix_reminders_delivery_lease_until", table_name="reminders")
    op.drop_column("reminders", "delivery_failed")
    op.drop_column("reminders", "delivery_attempts")
    op.drop_column("reminders", "next_attempt_at")
    op.drop_column("reminders", "delivery_lease_until")
    op.drop_column("reminders", "delivery_lease_token")

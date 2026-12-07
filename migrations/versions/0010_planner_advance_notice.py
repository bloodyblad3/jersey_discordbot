"""Add advance-notification scheduling to planner items.

Revision ID: 0010_planner_advance_notice
Revises: 0009_planner_delivery
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0010_planner_advance_notice"
down_revision = "0009_planner_delivery"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "planner_items", sa.Column("advance_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "planner_items",
        sa.Column("advance_sent", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("planner_items", "advance_sent")
    op.drop_column("planner_items", "advance_at")

"""Add planner delivery mode.

Revision ID: 0009_planner_delivery
Revises: 0008_planner_intervals
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0009_planner_delivery"
down_revision = "0008_planner_intervals"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "planner_items",
        sa.Column("delivery_mode", sa.String(), nullable=False, server_default="dm"),
    )


def downgrade() -> None:
    op.drop_column("planner_items", "delivery_mode")

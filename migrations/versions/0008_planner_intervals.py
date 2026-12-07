"""Add custom repeat intervals to planner items.

Revision ID: 0008_planner_intervals
Revises: 0007_planner_items
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0008_planner_intervals"
down_revision = "0007_planner_items"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "planner_items",
        sa.Column("interval_seconds", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("planner_items", "interval_seconds")

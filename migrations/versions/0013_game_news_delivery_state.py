"""Track pending and partially completed Game News deliveries.

Revision ID: 0013_game_news_delivery_state
Revises: 0012_planner_delivery_targets
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0013_game_news_delivery_state"
down_revision = "0012_planner_delivery_targets"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "game_news_deliveries",
        sa.Column("delivery_status", sa.String(), nullable=False, server_default="published"),
    )
    op.add_column(
        "game_news_deliveries",
        sa.Column("pinned", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.add_column(
        "game_news_deliveries",
        sa.Column("role_notified", sa.Boolean(), nullable=False, server_default=sa.true()),
    )


def downgrade() -> None:
    op.drop_column("game_news_deliveries", "role_notified")
    op.drop_column("game_news_deliveries", "pinned")
    op.drop_column("game_news_deliveries", "delivery_status")

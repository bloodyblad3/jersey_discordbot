"""Track planner delivery independently for channel and DM.

Revision ID: 0012_planner_delivery_targets
Revises: 0011_guild_channel_config
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0012_planner_delivery_targets"
down_revision = "0011_guild_channel_config"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "planner_items",
        sa.Column("channel_delivered", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "planner_items",
        sa.Column("dm_delivered", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("planner_items", "dm_delivered")
    op.drop_column("planner_items", "channel_delivered")

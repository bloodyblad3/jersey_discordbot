"""Add per-guild channel destinations for reminders and polls."""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0011_guild_channel_config"
down_revision = "0010_planner_advance_notice"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "guild_channel_configs",
        sa.Column("guild_id", sa.BigInteger(), primary_key=True, nullable=False),
        sa.Column("reminders_channel_id", sa.BigInteger(), nullable=True),
        sa.Column("polls_channel_id", sa.BigInteger(), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("guild_channel_configs")

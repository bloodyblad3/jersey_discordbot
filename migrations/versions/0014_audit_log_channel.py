"""Add an optional per-guild audit log destination."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0014_audit_log_channel"
down_revision = "0013_game_news_delivery_state"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "guild_channel_configs",
        sa.Column("audit_log_channel_id", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("guild_channel_configs", "audit_log_channel_id")

"""Add per-feed Reddit enablement and classifier category policy.

Revision ID: 0005_reddit_controls
Revises: 0004_reminder_delivery
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0005_reddit_controls"
down_revision = "0004_reminder_delivery"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "reddit_feeds",
        sa.Column("enabled", sa.Boolean(), server_default=sa.true(), nullable=False),
    )
    op.add_column(
        "reddit_feeds",
        sa.Column("filter_categories_json", sa.String(), server_default="null", nullable=False),
    )


def downgrade() -> None:
    op.drop_column("reddit_feeds", "filter_categories_json")
    op.drop_column("reddit_feeds", "enabled")

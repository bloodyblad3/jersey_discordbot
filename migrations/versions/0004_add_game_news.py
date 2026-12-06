"""Add configurable official game-news sources and delivery state.

Revision ID: 0004_add_game_news
Revises: 0003_remove_reaction_roles
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0004_add_game_news"
down_revision = "0003_remove_reaction_roles"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "game_news_sources",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("guild_id", sa.BigInteger(), nullable=False),
        sa.Column("game", sa.String(), nullable=False),
        sa.Column("provider", sa.String(), nullable=False, server_default="steam"),
        sa.Column("app_id", sa.Integer(), nullable=False),
        sa.Column("channel_id", sa.BigInteger(), nullable=False),
        sa.Column("role_id", sa.BigInteger(), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("guild_id", "provider", "app_id", name="uq_game_news_source"),
    )
    op.create_index("ix_game_news_sources_guild_id", "game_news_sources", ["guild_id"])
    op.create_table(
        "game_news_deliveries",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("guild_id", sa.BigInteger(), nullable=False),
        sa.Column("source_id", sa.Integer(), nullable=False),
        sa.Column("article_id", sa.String(), nullable=False),
        sa.Column("message_id", sa.BigInteger(), nullable=False),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["source_id"], ["game_news_sources.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("guild_id", "source_id", "article_id", name="uq_game_news_delivery"),
    )
    op.create_index("ix_game_news_deliveries_guild_id", "game_news_deliveries", ["guild_id"])
    op.create_table(
        "game_news_scheduler_state",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("last_regular_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_daily_moscow_date", sa.String(), nullable=True),
    )
    op.bulk_insert(
        sa.table("game_news_scheduler_state", sa.column("id", sa.Integer())),
        [{"id": 1}],
    )


def downgrade() -> None:
    op.drop_table("game_news_scheduler_state")
    op.drop_index("ix_game_news_deliveries_guild_id", table_name="game_news_deliveries")
    op.drop_table("game_news_deliveries")
    op.drop_index("ix_game_news_sources_guild_id", table_name="game_news_sources")
    op.drop_table("game_news_sources")

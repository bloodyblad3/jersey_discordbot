"""Add persistent planner items for notes, timers, reminders and events.

Revision ID: 0007_planner_items
Revises: 0006_add_game_news
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0007_planner_items"
down_revision = "0006_add_game_news"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "planner_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("guild_id", sa.Integer(), nullable=False),
        sa.Column("channel_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False, server_default="reminder"),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("body", sa.String(), nullable=False, server_default=""),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("timezone", sa.String(), nullable=False, server_default="UTC"),
        sa.Column("local_datetime", sa.String(), nullable=True),
        sa.Column("recurrence", sa.String(), nullable=False, server_default="none"),
        sa.Column("recurrence_anchor_day", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(), nullable=False, server_default="active"),
        sa.Column("delivery_lease_token", sa.String(), nullable=True),
        sa.Column("delivery_lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivery_attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_planner_items_guild_id", "planner_items", ["guild_id"])
    op.create_index("ix_planner_items_user_id", "planner_items", ["user_id"])
    op.create_index("ix_planner_items_kind", "planner_items", ["kind"])
    op.create_index("ix_planner_items_scheduled_at", "planner_items", ["scheduled_at"])
    op.create_index("ix_planner_items_status", "planner_items", ["status"])
    op.create_index(
        "ix_planner_items_delivery_lease_until", "planner_items", ["delivery_lease_until"]
    )
    op.create_index(
        "ix_planner_items_due",
        "planner_items",
        ["status", "scheduled_at", "next_attempt_at", "delivery_lease_until"],
    )


def downgrade() -> None:
    op.drop_index("ix_planner_items_due", table_name="planner_items")
    op.drop_index("ix_planner_items_delivery_lease_until", table_name="planner_items")
    op.drop_index("ix_planner_items_status", table_name="planner_items")
    op.drop_index("ix_planner_items_scheduled_at", table_name="planner_items")
    op.drop_index("ix_planner_items_kind", table_name="planner_items")
    op.drop_index("ix_planner_items_user_id", table_name="planner_items")
    op.drop_index("ix_planner_items_guild_id", table_name="planner_items")
    op.drop_table("planner_items")

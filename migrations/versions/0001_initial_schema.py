"""Initial Jersey schema.

Revision ID: 0001_initial
Revises:
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "reddit_feeds",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("guild_id", sa.Integer(), nullable=False),
        sa.Column("subreddit", sa.String(), nullable=False),
        sa.Column("channel_id", sa.Integer(), nullable=False),
        sa.Column("allowed_flairs_json", sa.String(), nullable=False),
        sa.Column("last_post_id", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_reddit_feeds_guild_id", "reddit_feeds", ["guild_id"])
    op.create_index("ix_reddit_feeds_subreddit", "reddit_feeds", ["subreddit"])

    op.create_table(
        "reaction_role_messages",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("guild_id", sa.Integer(), nullable=False),
        sa.Column("message_id", sa.Integer(), nullable=False),
        sa.Column("channel_id", sa.Integer(), nullable=False),
        sa.Column("emoji_role_map", sa.String(), nullable=False),
    )
    op.create_index("ix_reaction_role_messages_guild_id", "reaction_role_messages", ["guild_id"])
    op.create_index(
        "ix_reaction_role_messages_message_id",
        "reaction_role_messages",
        ["message_id"],
        unique=True,
    )

    op.create_table(
        "reddit_deliveries",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("guild_id", sa.Integer(), nullable=False),
        sa.Column("subreddit", sa.String(), nullable=False),
        sa.Column("post_id", sa.String(), nullable=False),
        sa.Column("channel_id", sa.Integer(), nullable=False),
        sa.Column("message_id", sa.Integer(), nullable=False),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("guild_id", "subreddit", "post_id", name="uq_reddit_delivery"),
    )
    op.create_index("ix_reddit_deliveries_guild_id", "reddit_deliveries", ["guild_id"])
    op.create_index("ix_reddit_deliveries_subreddit", "reddit_deliveries", ["subreddit"])

    op.create_table(
        "guild_join_roles",
        sa.Column("guild_id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("role_id", sa.Integer(), nullable=False),
    )

    op.create_table(
        "game_role_panels",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("guild_id", sa.Integer(), nullable=False),
        sa.Column("channel_id", sa.Integer(), nullable=False),
        sa.Column("message_id", sa.Integer(), nullable=False),
        sa.Column("roles_json", sa.String(), nullable=False),
    )
    op.create_index("ix_game_role_panels_guild_id", "game_role_panels", ["guild_id"])
    op.create_index(
        "ix_game_role_panels_message_id",
        "game_role_panels",
        ["message_id"],
        unique=True,
    )

    op.create_table(
        "polls",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("guild_id", sa.Integer(), nullable=False),
        sa.Column("channel_id", sa.Integer(), nullable=False),
        sa.Column("message_id", sa.Integer(), nullable=True),
        sa.Column("creator_id", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("options_json", sa.String(), nullable=False),
        sa.Column("allow_multiple", sa.Boolean(), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_closed", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_polls_guild_id", "polls", ["guild_id"])
    op.create_index("ix_polls_message_id", "polls", ["message_id"], unique=True)
    op.create_index("ix_polls_ends_at", "polls", ["ends_at"])

    op.create_table(
        "poll_votes",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("poll_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("choices_json", sa.String(), nullable=False),
        sa.UniqueConstraint("poll_id", "user_id", name="uq_poll_vote_user"),
    )
    op.create_index("ix_poll_votes_user_id", "poll_votes", ["user_id"])
    op.create_index("ix_poll_votes_poll_id", "poll_votes", ["poll_id"])

    op.create_table(
        "reminders",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("guild_id", sa.Integer(), nullable=False),
        sa.Column("channel_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("remind_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("timezone", sa.String(), nullable=False),
        sa.Column("local_datetime", sa.String(), nullable=False),
        sa.Column("repeat_yearly", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_reminders_guild_id", "reminders", ["guild_id"])
    op.create_index("ix_reminders_user_id", "reminders", ["user_id"])
    op.create_index("ix_reminders_remind_at", "reminders", ["remind_at"])

    op.create_table(
        "guild_voice_configs",
        sa.Column("guild_id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("lobby_channel_id", sa.Integer(), nullable=False),
        sa.Column("category_id", sa.Integer(), nullable=False),
        sa.Column("default_user_limit", sa.Integer(), nullable=False),
    )

    op.create_table(
        "temporary_voice_rooms",
        sa.Column("channel_id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("guild_id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_temporary_voice_rooms_guild_id", "temporary_voice_rooms", ["guild_id"])

    op.create_table(
        "voice_preferences",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("guild_id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Integer(), nullable=False),
        sa.Column("room_name", sa.String(), nullable=True),
        sa.Column("user_limit", sa.Integer(), nullable=False),
        sa.Column("is_locked", sa.Boolean(), nullable=False),
        sa.Column("access_json", sa.String(), nullable=False),
        sa.UniqueConstraint("guild_id", "owner_id", name="uq_voice_preferences_owner"),
    )
    op.create_index("ix_voice_preferences_guild_id", "voice_preferences", ["guild_id"])
    op.create_index("ix_voice_preferences_owner_id", "voice_preferences", ["owner_id"])


def downgrade() -> None:
    # Baseline downgrade is intentionally destructive and is not supported.
    raise RuntimeError("The initial schema migration cannot be downgraded safely")

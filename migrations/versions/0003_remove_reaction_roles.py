"""Remove the unused legacy reaction-role storage.

Revision ID: 0003_remove_reaction_roles
Revises: 0002_integrity
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003_remove_reaction_roles"
down_revision = "0002_integrity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "reaction_role_messages" in inspector.get_table_names():
        count = (
            op.get_bind()
            .execute(sa.text("SELECT COUNT(*) FROM reaction_role_messages"))
            .scalar_one()
        )
        if count:
            raise RuntimeError(
                "Migration 0003 aborted: reaction_role_messages is not empty. No rows were deleted."
            )
        op.drop_table("reaction_role_messages")


def downgrade() -> None:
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

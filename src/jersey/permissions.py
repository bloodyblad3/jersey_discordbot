from __future__ import annotations

import discord


def is_guild_owner(interaction: discord.Interaction) -> bool:
    """Whether the actor owns the guild in which this interaction runs."""
    guild = interaction.guild
    return guild is not None and interaction.user.id == guild.owner_id


def is_guild_admin(interaction: discord.Interaction) -> bool:
    """Guild owner or a member with the Administrator permission.

    Application ownership is deliberately not consulted: it grants no authority
    over an unrelated guild.
    """
    if interaction.guild is None:
        return False
    if is_guild_owner(interaction):
        return True
    permissions = getattr(interaction.user, "guild_permissions", None)
    return bool(permissions and permissions.administrator)


def can_manage_roles(interaction: discord.Interaction) -> bool:
    return is_guild_admin(interaction)


def can_manage_reddit(interaction: discord.Interaction) -> bool:
    return is_guild_admin(interaction)


def can_manage_voice(interaction: discord.Interaction) -> bool:
    return is_guild_admin(interaction)


def can_manage_bot(interaction: discord.Interaction) -> bool:
    """Guild-scoped bot settings are controlled by this server's owner."""
    return is_guild_owner(interaction)

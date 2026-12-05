"""Legacy extension path. Slash commands now live in jersey.cogs.commands."""

from __future__ import annotations

from discord.ext import commands


async def setup(bot: commands.Bot) -> None:
    """Retain the old extension import path without registering duplicate commands."""
    return None

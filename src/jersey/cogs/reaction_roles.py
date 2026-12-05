from __future__ import annotations

import logging

import discord
from discord.ext import commands
from sqlmodel import select

from jersey.database import get_session
from jersey.models import ReactionRoleMessage
from jersey.utils.json_data import load_json_object

log = logging.getLogger(__name__)


class ReactionRolesCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent) -> None:
        if payload.member and payload.member.bot:
            return
        await self._handle_reaction(payload, add=True)

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent) -> None:
        await self._handle_reaction(payload, add=False)

    async def _handle_reaction(self, payload: discord.RawReactionActionEvent, *, add: bool) -> None:
        if payload.guild_id is None:
            return
        async with get_session() as session:
            message_config = (
                await session.exec(
                    select(ReactionRoleMessage).where(
                        ReactionRoleMessage.message_id == payload.message_id
                    )
                )
            ).first()
        if message_config is None:
            return

        stored_mapping = load_json_object(message_config.emoji_role_map)
        emoji_role_map = {
            emoji: role_id
            for emoji, role_id in stored_mapping.items()
            if emoji and type(role_id) is int and role_id > 0
        }
        if not emoji_role_map:
            log.warning("Invalid reaction-role mapping for message %s", payload.message_id)
            return
        role_id = emoji_role_map.get(str(payload.emoji))
        if role_id is None:
            return

        guild = self.bot.get_guild(payload.guild_id)
        if guild is None:
            return
        role = guild.get_role(role_id)
        if role is None:
            log.warning("Reaction role %s no longer exists in guild %s", role_id, guild.id)
            return

        member = payload.member or guild.get_member(payload.user_id)
        if member is None:
            try:
                member = await guild.fetch_member(payload.user_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                log.warning(
                    "Could not resolve reaction user %s in guild %s",
                    payload.user_id,
                    guild.id,
                )
                return
        if member.bot:
            return

        try:
            if add:
                await member.add_roles(role, reason="Reaction role")
            else:
                await member.remove_roles(role, reason="Reaction role removed")
        except discord.Forbidden:
            log.warning("Missing permission to update role %s in guild %s", role.id, guild.id)
        except discord.HTTPException:
            log.exception("Discord rejected reaction-role update for member %s", member.id)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(ReactionRolesCog(bot))

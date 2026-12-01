import json

import nextcord
from loguru import logger
from nextcord.ext import commands
from sqlmodel import select

from jersey.database import get_session
from jersey.models import ReactionRoleMessage


class ReactionRolesCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: nextcord.RawReactionActionEvent) -> None:
        if payload.member and payload.member.bot:
            return
        await self._handle_reaction(payload, add=True)

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload: nextcord.RawReactionActionEvent) -> None:
        await self._handle_reaction(payload, add=False)

    async def _handle_reaction(self, payload: nextcord.RawReactionActionEvent, add: bool) -> None:
        async with get_session() as session:
            rr_msg = (await session.exec(
                select(ReactionRoleMessage).where(
                    ReactionRoleMessage.message_id == payload.message_id
                )
            )).first()
            if not rr_msg:
                return

            emoji_role_map: dict[str, int] = json.loads(rr_msg.emoji_role_map)
            emoji_key = str(payload.emoji)
            role_id = emoji_role_map.get(emoji_key)
            if not role_id:
                return

            guild = self.bot.get_guild(payload.guild_id)
            if not guild:
                return
            role = guild.get_role(role_id)
            if not role:
                return

            member = payload.member or guild.get_member(payload.user_id)
            if not member:
                return

            try:
                if add:
                    await member.add_roles(role, reason="Reaction role")
                else:
                    await member.remove_roles(role, reason="Reaction role removed")
            except nextcord.HTTPException:
                pass


def setup(bot: commands.Bot) -> None:
    bot.add_cog(ReactionRolesCog(bot))
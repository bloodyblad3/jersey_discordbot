from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from jersey.utils.embeds import send_embed


class ChannelsCommandsCog(commands.Cog):
    channels = app_commands.Group(name="channels", description="Управлять каналами сервера")
    private = app_commands.Group(
        name="private",
        description="Создать приватный канал",
        parent=channels,
    )

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @private.command(
        name="create",
        description="Создать канал, видимый только одной роли",
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def create_private_channel(
        self,
        interaction: discord.Interaction,
        name: str,
        role: discord.Role,
        topic: str = "",
    ) -> None:
        guild = interaction.guild
        if guild is None or role.guild.id != guild.id:
            await send_embed(
                interaction,
                self.bot,
                "Выберите роль этого сервера.",
            )
            return
        await interaction.response.defer(ephemeral=True)
        bot_member = guild.me
        if bot_member is None:
            await send_embed(
                interaction,
                self.bot,
                "Не удалось определить участника-бота.",
            )
            return
        if not bot_member.guild_permissions.manage_channels:
            await send_embed(
                interaction,
                self.bot,
                "❌ Боту нужно право Manage Channels.",
            )
            return
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            role: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=False,
                add_reactions=True,
                read_message_history=True,
            ),
            bot_member: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                manage_channels=True,
                manage_messages=True,
            ),
        }
        try:
            channel = await guild.create_text_channel(
                name=name,
                topic=topic,
                overwrites=overwrites,
                reason=f"Создано {interaction.user} для {role.name}",
            )
        except discord.Forbidden:
            await send_embed(
                interaction,
                self.bot,
                "❌ У бота нет права `Manage Channels`.",
            )
            return
        await send_embed(
            interaction,
            self.bot,
            f"✅ Канал {channel.mention} создан. Виден только роли {role.mention}.",
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(ChannelsCommandsCog(bot))

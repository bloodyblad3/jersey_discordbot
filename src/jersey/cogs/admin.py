from __future__ import annotations

import logging
import platform
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from jersey.utils.embeds import create_embed

if TYPE_CHECKING:
    from jersey.bot import JerseyBot

log = logging.getLogger(__name__)


class AdminCog(commands.Cog):
    def __init__(self, bot: JerseyBot) -> None:
        self.bot = bot

    @app_commands.command(
        name="status", description="Показать статус бота и системы (только владелец)"
    )
    async def status(self, interaction: discord.Interaction) -> None:
        if not await self.bot.is_owner(interaction.user):
            await interaction.response.send_message("Отказано.", ephemeral=True)
            return
        latency = round(self.bot.latency * 1000, 2)
        guilds = len(self.bot.guilds)
        users = sum(guild.member_count or 0 for guild in self.bot.guilds)
        embed = create_embed(
            title="📊 Статус Jersey",
            description="Системная информация и статистика бота.",
            guild=interaction.guild,
            bot=self.bot,
        )
        embed.add_field(name="Задержка (Ping)", value=f"`{latency} ms`", inline=True)
        embed.add_field(name="Серверов", value=f"`{guilds}`", inline=True)
        embed.add_field(name="Пользователей", value=f"`{users}`", inline=True)
        embed.add_field(name="Python", value=f"`{platform.python_version()}`", inline=True)
        embed.add_field(
            name="ОС",
            value=f"`{platform.system()} {platform.release()}`",
            inline=False,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="shutdown", description="Выключить бота (только владелец)")
    async def shutdown(self, interaction: discord.Interaction) -> None:
        if not await self.bot.is_owner(interaction.user):
            await interaction.response.send_message("Отказано.", ephemeral=True)
            return
        embed = create_embed(
            "🔴 Завершение работы",
            "Бот выключается. Процесс завершится.",
            interaction.guild,
            bot=self.bot,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)
        log.warning("Shutdown requested by the bot owner")
        await self.bot.close()

    @app_commands.command(
        name="restart", description="Перезапустить процесс бота (только владелец)"
    )
    async def restart(self, interaction: discord.Interaction) -> None:
        if not await self.bot.is_owner(interaction.user):
            await interaction.response.send_message("Отказано.", ephemeral=True)
            return
        embed = create_embed(
            "🔄 Перезапуск",
            "Бот перезапускается после корректного завершения текущего процесса...",
            interaction.guild,
            bot=self.bot,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)
        log.warning("Restart requested by the bot owner")
        self.bot.restart_requested = True
        await self.bot.close()


async def setup(bot: JerseyBot) -> None:
    await bot.add_cog(AdminCog(bot))

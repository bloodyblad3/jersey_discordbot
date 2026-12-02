from __future__ import annotations

import logging
import os
import platform
import sys

import discord
from discord import app_commands
from discord.ext import commands

from jersey.utils.embeds import create_embed

log = logging.getLogger(__name__)


class AdminCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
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
            "Бот перезагружается...",
            interaction.guild,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)
        log.warning("Restart requested by the bot owner")
        await self.bot.close()
        os.execv(sys.executable, [sys.executable, "-m", "jersey"])  # nosec B606


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(AdminCog(bot))

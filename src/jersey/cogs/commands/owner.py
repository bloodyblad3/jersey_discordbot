from __future__ import annotations

import logging
import platform
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from jersey.permissions import is_guild_owner
from jersey.utils.embeds import create_embed, send_embed

if TYPE_CHECKING:
    from jersey.bot import JerseyBot

log = logging.getLogger(__name__)


class OwnerCommandsCog(commands.Cog):
    owner_group = app_commands.Group(name="bot", description="Команды владельца бота")

    def __init__(self, bot: JerseyBot) -> None:
        self.bot = bot

    @app_commands.command(name="help", description="Показать справку по командам Jersey")
    async def help(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        is_owner = guild is not None and interaction.user.id == guild.owner_id
        is_admin = isinstance(interaction.user, discord.Member) and (
            interaction.user.guild_permissions.administrator
        )
        embed = create_embed(
            title="Jersey — справка",
            description="Команды, доступные тебе на этом сервере.",
            guild=guild,
            bot=self.bot,
        )
        embed.add_field(
            name="Для всех участников",
            value=(
                "`/voice panel` · открыть меню своей временной комнаты\n"
                "`/poll create` · создать голосование\n"
                "`/poll close` · завершить своё голосование\n"
                "`/remind create` · создать напоминание\n"
                "`/remind list` · посмотреть свои напоминания\n"
                "`/remind cancel` · отменить своё напоминание"
            ),
            inline=False,
        )
        if is_admin or is_owner:
            embed.add_field(
                name="Администрирование",
                value=(
                    "`/reddit add`, `/reddit list`, `/reddit remove`, `/reddit status` · Reddit-ленты\n"
                    "`/roles game add`, `/roles game remove` · игровые роли\n"
                    "`/roles reaction add/list/edit/remove` · роли за реакции\n"
                    "`/roles join set/clear` · роль новичка\n"
                    "`/roles give` · выдать роль участнику\n"
                    "`/create embed` · опубликовать Embed-сообщение"
                ),
                inline=False,
            )
        if is_owner:
            embed.add_field(
                name="Владелец сервера",
                value=(
                    "`/voice setup` · выбрать категорию временных комнат\n"
                    "`/bot ping`, `/bot status` · состояние бота на этом сервере"
                ),
                inline=False,
            )
        if await self.bot.is_owner(interaction.user):
            embed.add_field(
                name="Владелец Discord-приложения",
                value="`/bot restart`, `/bot shutdown` · глобальное управление процессом",
                inline=False,
            )
        embed.set_footer(text="Jersey • Systems  ·  Доступность команд зависит от твоих прав")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @owner_group.command(name="ping", description="Проверить задержку Discord")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    async def ping(self, interaction: discord.Interaction) -> None:
        if not is_guild_owner(interaction):
            await send_embed(
                interaction,
                self.bot,
                "Отказано.",
            )
            return
        latency = round(self.bot.latency * 1000, 1)
        await send_embed(
            interaction,
            self.bot,
            f"🏓 Pong: **{latency} ms**",
        )

    @owner_group.command(
        name="status", description="Показать статус бота на этом сервере (владелец сервера)"
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    async def status(self, interaction: discord.Interaction) -> None:
        # This is a guild-scoped health view, not application-wide process control.
        if not is_guild_owner(interaction):
            await send_embed(interaction, self.bot, "Эта команда доступна владельцу сервера.")
            return
        latency = round(self.bot.latency * 1000, 2)
        guilds = 1
        users = interaction.guild.member_count or 0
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

    @owner_group.command(name="restart", description="Перезапустить процесс бота (только владелец)")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    async def restart(self, interaction: discord.Interaction) -> None:
        if not await self.bot.is_owner(interaction.user):
            await send_embed(interaction, self.bot, "Отказано.")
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

    @owner_group.command(name="shutdown", description="Выключить бота (только владелец)")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    async def shutdown(self, interaction: discord.Interaction) -> None:
        if not await self.bot.is_owner(interaction.user):
            await send_embed(interaction, self.bot, "Отказано.")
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


async def setup(bot: JerseyBot) -> None:
    await bot.add_cog(OwnerCommandsCog(bot))

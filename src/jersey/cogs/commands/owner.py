from __future__ import annotations

import logging
import platform
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy import func
from sqlalchemy.engine import make_url
from sqlmodel import col, select

from jersey.config import PROJECT_ROOT, settings
from jersey.database import get_session
from jersey.models import GameNewsDelivery, GameNewsSource, PlannerItem, RedditFeed
from jersey.permissions import can_manage_bot, is_guild_admin, is_guild_owner
from jersey.utils.embeds import create_embed, send_embed

if TYPE_CHECKING:
    from jersey.bot import JerseyBot

log = logging.getLogger(__name__)


def _format_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return f"{value:.1f} TB"


def _resolved_path(path: Path) -> Path:
    return path if path.is_absolute() else PROJECT_ROOT / path


def _sqlite_path(database_url: str) -> Path | None:
    try:
        database = make_url(database_url).database
    except (ValueError, TypeError):
        return None
    if not database or database == ":memory:":
        return None
    return _resolved_path(Path(database))


def _file_size_with_wal(path: Path | None) -> int | None:
    if path is None:
        return None
    candidates = (path, Path(f"{path}-wal"))
    if not any(candidate.exists() for candidate in candidates):
        return None
    return sum(candidate.stat().st_size for candidate in candidates if candidate.is_file())


def _loop_is_running(cog: commands.Cog | None, loop_name: str) -> bool:
    loop = getattr(cog, loop_name, None)
    is_running = getattr(loop, "is_running", None)
    return bool(is_running()) if callable(is_running) else False


class OwnerCommandsCog(commands.Cog):
    owner_group = app_commands.Group(name="bot", description="Команды владельца бота")

    def __init__(self, bot: JerseyBot) -> None:
        self.bot = bot

    @app_commands.command(name="help", description="Показать справку по командам Jersey")
    async def help(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        is_owner = is_guild_owner(interaction)
        is_admin = is_guild_admin(interaction)
        embed = create_embed(
            title="Jersey · Справка",
            description="Команды, доступные тебе на этом сервере.",
            guild=guild,
            bot=self.bot,
        )
        embed.add_field(
            name="Для всех участников",
            value=(
                "`/voice panel` · открыть панель своей временной комнаты\n"
                "`/poll` · открыть панель голосований\n"
                "`/remind` · открыть планировщик: заметки, таймеры и напоминания"
            ),
            inline=False,
        )
        if is_admin or is_owner:
            embed.add_field(
                name="Администрирование",
                value=(
                    "`/reddit` · панель Reddit-лент\n"
                    "`/news` · панель официальных новостей игр\n"
                    "`/roles game add/remove` · управление игровыми ролями\n"
                    "`/admin` · настройки Reminders, Polls, Voice и Roles\n"
                    "`/embeds create`, `/embeds edit` · создать или изменить Embed-сообщение\n"
                    "`/embeds image` · опубликовать изображение без Embed"
                ),
                inline=False,
            )
        if is_owner:
            embed.add_field(
                name="Владелец сервера",
                value=("`/bot ping`, `/bot status` · состояние бота на этом сервере"),
                inline=False,
            )
        if await self.bot.is_owner(interaction.user):
            embed.add_field(
                name="Владелец Discord-приложения",
                value="`/bot restart`, `/bot shutdown` · глобальное управление процессом",
                inline=False,
            )
        embed.set_footer(text="Jersey • Systems")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @owner_group.command(name="ping", description="Проверить задержку Discord")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.check(can_manage_bot)
    async def ping(self, interaction: discord.Interaction) -> None:
        if not can_manage_bot(interaction):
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
    @app_commands.check(can_manage_bot)
    async def status(self, interaction: discord.Interaction) -> None:
        # This is a guild-scoped health view, not application-wide process control.
        guild = interaction.guild
        if guild is None or not can_manage_bot(interaction):
            await send_embed(interaction, self.bot, "Эта команда доступна владельцу сервера.")
            return
        latency = round(self.bot.latency * 1000, 2)
        main_db_path = _sqlite_path(settings.database_url)
        reddit_db_path = _resolved_path(settings.reddit_state_db)
        backup_path = _resolved_path(settings.backup_directory)

        disk = shutil.disk_usage(PROJECT_ROOT)
        disk_used = disk.total - disk.free
        disk_percent = (disk_used / disk.total * 100) if disk.total else 0

        database_state = "ошибка"
        feed_count = planner_count = news_source_count = pending_news_count = 0
        try:
            async with get_session() as session:
                await session.exec(select(1))
                feed_count = int(
                    (await session.exec(select(func.count()).select_from(RedditFeed))).one()
                )
                planner_count = int(
                    (
                        await session.exec(
                            select(func.count())
                            .select_from(PlannerItem)
                            .where(PlannerItem.status == "active")
                        )
                    ).one()
                )
                news_source_count = int(
                    (
                        await session.exec(
                            select(func.count())
                            .select_from(GameNewsSource)
                            .where(col(GameNewsSource.enabled).is_(True))
                        )
                    ).one()
                )
                pending_news_count = int(
                    (
                        await session.exec(
                            select(func.count())
                            .select_from(GameNewsDelivery)
                            .where(
                                (col(GameNewsDelivery.pinned).is_(False))
                                | (col(GameNewsDelivery.role_notified).is_(False))
                            )
                        )
                    ).one()
                )
            database_state = "доступна"
        except Exception:
            log.exception("Could not collect Jersey database diagnostics")

        reddit_running = _loop_is_running(self.bot.get_cog("RedditCog"), "check_feeds")
        news_running = _loop_is_running(self.bot.get_cog("GameNewsCog"), "scheduler")

        backup_sets = (
            sorted(
                (item for item in backup_path.glob("jersey-*") if item.is_dir()),
                key=lambda item: item.stat().st_mtime,
                reverse=True,
            )
            if backup_path.exists()
            else []
        )
        backup_bytes = sum(
            file.stat().st_size
            for snapshot in backup_sets
            for file in snapshot.rglob("*")
            if file.is_file()
        )
        latest_backup = (
            discord.utils.format_dt(
                datetime.fromtimestamp(backup_sets[0].stat().st_mtime, tz=UTC),
                style="R",
            )
            if backup_sets
            else "не найдена"
        )

        def size_label(value: int | None) -> str:
            return _format_size(value) if value is not None else "файл не найден"

        embed = create_embed(
            title="📊 Диагностика Jersey",
            description="Состояние подсистем и использование локального хранилища.",
            guild=guild,
            bot=self.bot,
        )
        embed.add_field(
            name="Подсистемы",
            value=(
                f"Discord Gateway · `{latency} ms`\n"
                f"Основная БД · **{database_state}**\n"
                f"Reddit Parser · **{'работает' if reddit_running else 'остановлен'}**\n"
                f"Game News · **{'работает' if news_running else 'остановлен'}**"
            ),
            inline=False,
        )
        embed.add_field(
            name="Локальные базы данных",
            value=(
                f"Jersey · `{size_label(_file_size_with_wal(main_db_path))}`\n"
                f"Reddit · `{size_label(_file_size_with_wal(reddit_db_path))}`"
            ),
            inline=True,
        )
        embed.add_field(
            name="Резервные копии",
            value=(
                f"Наборов · `{len(backup_sets)}`\n"
                f"Общий размер · `{_format_size(backup_bytes)}`\n"
                f"Последняя · {latest_backup}"
            ),
            inline=True,
        )
        embed.add_field(
            name="Активность",
            value=(
                f"Reddit-ленты · `{feed_count}`\n"
                f"Источники Game News · `{news_source_count}`\n"
                f"Незавершённые доставки новостей · `{pending_news_count}`\n"
                f"Активные записи планировщика · `{planner_count}`"
            ),
            inline=False,
        )
        embed.add_field(
            name="Диск хостинга",
            value=(
                f"Использовано · `{_format_size(disk_used)} / {_format_size(disk.total)}"
                f" ({disk_percent:.1f}%)`\n"
                f"Свободно · `{_format_size(disk.free)}`"
            ),
            inline=False,
        )
        embed.add_field(
            name="Среда",
            value=(
                f"Python · `{platform.python_version()}`\n"
                f"ОС · `{platform.system()} {platform.release()}`"
            ),
            inline=False,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @owner_group.command(name="restart", description="Перезапустить процесс бота (только владелец)")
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

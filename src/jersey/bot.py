from __future__ import annotations

import asyncio
import logging

import discord
from discord.ext import commands
from sqlalchemy import func
from sqlmodel import select

from jersey.backup import _database_path, backup_databases
from jersey.config import settings
from jersey.database import close_db, get_session, init_db
from jersey.models import RedditFeed
from jersey.parsers.reddit.state import RedditStateStore
from jersey.services.audit import AuditLogService
from jersey.utils.embeds import send_embed
from jersey.utils.subreddit import normalize_subreddit

log = logging.getLogger(__name__)


def _interaction_command_name(data: object) -> str:
    """Return slash-command and subcommand names without inspecting option values."""
    if not isinstance(data, dict):
        return "unknown"
    parts = [str(data.get("name") or "unknown")]
    options = data.get("options")
    while isinstance(options, list):
        child = next(
            (
                option
                for option in options
                if isinstance(option, dict) and option.get("type") in (1, 2)
            ),
            None,
        )
        if child is None:
            break
        parts.append(str(child.get("name") or "unknown"))
        options = child.get("options")
    return " ".join(parts)


EXTENSIONS = (
    "jersey.cogs.reddit",
    "jersey.cogs.game_news",
    "jersey.cogs.community",
    "jersey.cogs.commands.reddit",
    "jersey.cogs.commands.roles",
    "jersey.cogs.commands.owner",
    "jersey.cogs.admin",
    "jersey.cogs.polls",
    "jersey.cogs.reminders",
    "jersey.cogs.temporary_voice",
)


class JerseyBot(commands.Bot):
    """Discord adapter responsible for startup, extensions and application commands."""

    def __init__(self) -> None:
        intents = discord.Intents.none()
        intents.guilds = True
        intents.guild_messages = True
        intents.members = True
        intents.voice_states = True
        super().__init__(
            command_prefix=commands.when_mentioned,
            intents=intents,
            allowed_mentions=discord.AllowedMentions.none(),
            help_command=None,
        )
        self.restart_requested = False
        self._closing = False
        self._closed = False
        self._backup_task: asyncio.Task[None] | None = None
        self.audit_logs = AuditLogService(self)
        self.tree.on_error = self.on_app_command_error

    async def setup_hook(self) -> None:
        log.info("[04] Инициализация базы данных")
        await init_db()
        await asyncio.to_thread(RedditStateStore, settings.reddit_state_db)
        await self.audit_logs.load_config()
        await self.audit_logs.start()
        log.info("[05] Основная БД, состояние Reddit и аудит готовы")
        log.info("[06] Загрузка Reddit-лент из конфигурации")
        await self._seed_configured_feeds()
        log.info("[07] Загрузка расширений и команд")
        for extension in EXTENSIONS:
            await self.load_extension(extension)
            log.info("Загружено расширение: %s", extension)

        self._backup_task = asyncio.create_task(self._run_backup_schedule())
        log.info("[08] Синхронизация slash-команд с Discord")
        if settings.discord_guild_id:
            guild = discord.Object(id=settings.discord_guild_id)
            self.tree.copy_global_to(guild=guild)
            synced = await self.tree.sync(guild=guild)
            log.info("Синхронизировано %d команд для сервера %s", len(synced), guild.id)
        else:
            synced = await self.tree.sync()
            log.info("Синхронизировано %d глобальных команд", len(synced))
        log.info("[09] Инициализация завершена; ожидание подключения к Discord")

    async def _run_backup_schedule(self) -> None:
        while not self.is_closed():
            try:
                result = await asyncio.to_thread(
                    backup_databases,
                    _database_path(settings.database_url),
                    settings.reddit_state_db,
                    settings.backup_directory,
                    retention_count=settings.backup_retention_count,
                    max_size_bytes=settings.backup_max_size_mb * 1024 * 1024,
                )
                log.info("Локальная резервная копия успешно создана: %s", result)
            except Exception:
                log.exception("Не удалось создать локальную резервную копию")
            await asyncio.sleep(settings.backup_interval_hours * 3600)

    async def _seed_configured_feeds(self) -> None:
        if not settings.discord_guild_id:
            log.info("DISCORD_GUILD_ID не задан; Reddit-ленты берутся из базы данных")
            return
        async with get_session() as session:
            added = 0
            for configured in settings.feeds:
                subreddit = normalize_subreddit(configured.subreddit)
                if not subreddit:
                    log.warning("Пропущена Reddit-лента с пустым subreddit")
                    continue
                existing = (
                    await session.exec(
                        select(RedditFeed).where(
                            RedditFeed.guild_id == settings.discord_guild_id,
                            func.lower(RedditFeed.subreddit) == subreddit,
                        )
                    )
                ).first()
                if existing is None:
                    session.add(
                        RedditFeed(
                            guild_id=settings.discord_guild_id,
                            subreddit=subreddit,
                            channel_id=configured.channel_id,
                        )
                    )
                    added += 1
            await session.commit()
            log.info("Конфигурация Reddit: добавлено %d новых лент", added)


    async def on_member_join(self, member: discord.Member) -> None:
        self.audit_logs.log_event(
            member.guild.id,
            "Участник присоединился",
            f"**Участник:** {member.mention}\n**ID:** `{member.id}`",
            timestamp=discord.utils.utcnow(),
        )

    async def on_member_remove(self, member: discord.Member) -> None:
        self.audit_logs.log_event(
            member.guild.id,
            "Участник покинул сервер",
            f"**Участник:** {discord.utils.escape_markdown(member.display_name)} "
            f"(`{member.id}`)",
            timestamp=discord.utils.utcnow(),
        )

    async def on_member_update(
        self,
        before: discord.Member,
        after: discord.Member,
    ) -> None:
        before_roles = {role.id: role for role in before.roles if role.id != before.guild.id}
        after_roles = {role.id: role for role in after.roles if role.id != after.guild.id}
        added = [after_roles[key].name for key in after_roles.keys() - before_roles.keys()]
        removed = [before_roles[key].name for key in before_roles.keys() - after_roles.keys()]
        if not added and not removed:
            return
        details: list[str] = [
            f"**Участник:** {after.mention}",
            f"**ID:** `{after.id}`",
        ]
        if added:
            names = ", ".join(discord.utils.escape_markdown(name) for name in sorted(added)[:20])
            details.append(f"**Добавлены роли:** {names}")
        if removed:
            names = ", ".join(discord.utils.escape_markdown(name) for name in sorted(removed)[:20])
            details.append(f"**Удалены роли:** {names}")
        self.audit_logs.log_event(
            after.guild.id,
            "Изменение ролей участника",
            "\n".join(details),
            timestamp=discord.utils.utcnow(),
        )

    async def on_message(self, message: discord.Message) -> None:
        # Only author/channel metadata is passed to the audit logger.
        if message.guild is not None and not message.author.bot:
            self.audit_logs.log_event(
                message.guild.id,
                "Создано сообщение",
                f"**Автор:** {message.author.mention} (`{message.author.id}`)\n"
                f"**Канал:** <#{message.channel.id}>",
                timestamp=message.created_at,
            )
        await self.process_commands(message)

    async def on_interaction(self, interaction: discord.Interaction) -> None:
        if (
            interaction.type is not discord.InteractionType.application_command
            or interaction.guild_id is None
            or getattr(interaction.user, "bot", False)
        ):
            return
        command_name = _interaction_command_name(interaction.data)
        self.audit_logs.log_event(
            interaction.guild_id,
            "Использована slash-команда",
            f"**Пользователь:** {interaction.user.mention} (`{interaction.user.id}`)\n"
            f"**Команда:** `/{discord.utils.escape_markdown(command_name)}`\n"
            f"**Сервер:** `{interaction.guild_id}`\n"
            f"**Канал:** <#{interaction.channel_id}>",
            timestamp=interaction.created_at,
        )

    async def on_app_command_error(
        self,
        interaction: discord.Interaction,
        error: discord.app_commands.AppCommandError,
    ) -> None:
        original = getattr(error, "original", error)
        log.error(
            "Application command %s failed",
            interaction.command.qualified_name if interaction.command else "<unknown>",
            exc_info=(type(original), original, original.__traceback__),
        )
        if isinstance(error, discord.app_commands.MissingPermissions):
            message = "❌ У вас недостаточно прав для этой команды."
        elif isinstance(error, discord.app_commands.BotMissingPermissions):
            message = "❌ Боту не хватает прав для выполнения этой команды."
        elif isinstance(error, discord.app_commands.CheckFailure):
            message = "❌ У вас нет доступа к этой операции согласно политике сервера."
        else:
            message = "Не удалось выполнить команду. Проверьте права бота и настройки сервера."
        if not interaction.response.is_done():
            await send_embed(
                interaction,
                self,
                message,
            )
        else:
            await send_embed(
                interaction,
                self,
                message,
            )

    async def close(self) -> None:
        if self._closed or self._closing:
            return
        self._closing = True
        log.info("[90] Остановка фоновых задач и расширений")
        try:
            if self._backup_task is not None:
                self._backup_task.cancel()
                await asyncio.gather(self._backup_task, return_exceptions=True)
                self._backup_task = None
            await self.audit_logs.close()
            for extension in reversed(EXTENSIONS):
                if extension in self.extensions:
                    await self.unload_extension(extension)
                    log.info("Остановлено расширение: %s", extension)
            log.info("[91] Закрытие Discord-клиента")
            await super().close()
        finally:
            log.info("[92] Закрытие пула подключений к базе данных")
            try:
                await close_db()
            finally:
                self._closed = True
                self._closing = False
                log.info("[93] Завершение работы приложения")

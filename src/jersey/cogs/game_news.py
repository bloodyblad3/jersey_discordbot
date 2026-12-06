from __future__ import annotations

import asyncio
import logging
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TypeGuard
from zoneinfo import ZoneInfo

import discord
from discord import app_commands
from discord.ext import commands, tasks
from sqlalchemy.exc import IntegrityError
from sqlmodel import select

from jersey.config import settings
from jersey.database import get_session
from jersey.models import GameNewsDelivery, GameNewsSchedulerState, GameNewsSource
from jersey.permissions import is_guild_admin
from jersey.services.process import ProcessExecutionError, run_json_process
from jersey.utils.embeds import create_embed, create_game_news_embed

log = logging.getLogger(__name__)
MOSCOW = ZoneInfo("Europe/Moscow")
JSONDict = dict[str, Any]


def _is_dict(value: object) -> TypeGuard[JSONDict]:
    return isinstance(value, dict) and all(isinstance(key, str) for key in value)


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _select_articles_for_delivery(
    articles: list[JSONDict],
    cutoff: int,
    *,
    has_previous_delivery: bool,
) -> list[JSONDict]:
    valid = [
        article
        for article in articles
        if isinstance(article.get("published_at"), int)
        and int(article["published_at"]) > 0
        and isinstance(article.get("id"), str)
        and article["id"]
    ]
    valid.sort(key=lambda item: int(item["published_at"]), reverse=True)
    selected = [
        article for article in valid if int(article["published_at"]) >= cutoff
    ]
    if not has_previous_delivery:
        historical = [
            article for article in valid if int(article["published_at"]) < cutoff
        ]
        if historical:
            selected.append(historical[0])
    return selected


class GameNewsCog(commands.Cog):
    """Discord delivery and scheduling adapter for the isolated official-news parser."""

    news_group = app_commands.Group(name="news", description="Официальные новости игр")

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._poll_lock = asyncio.Lock()
        self._last_force_at: float | None = None

    async def cog_load(self) -> None:
        async with get_session() as session:
            state = await session.get(GameNewsSchedulerState, 1)
            if state is None:
                session.add(GameNewsSchedulerState(id=1))
                await session.commit()
        self.scheduler.start()
        log.info("Game News scheduler started: every 4 hours + daily 03:15 Europe/Moscow")

    async def cog_unload(self) -> None:
        self.scheduler.cancel()
        task = self.scheduler.get_task()
        if task is not None and task is not asyncio.current_task():
            try:
                await task
            except asyncio.CancelledError:
                pass

    @tasks.loop(minutes=1)
    async def scheduler(self) -> None:
        try:
            await self._scheduled_tick()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Game News scheduler tick failed")

    @scheduler.before_loop
    async def before_scheduler(self) -> None:
        await self.bot.wait_until_ready()

    def _parser_environment(self) -> dict[str, str]:
        keys = (
            "PATH",
            "PYTHONHOME",
            "SYSTEMROOT",
            "WINDIR",
            "TEMP",
            "TMP",
            "TMPDIR",
            "LANG",
            "LC_ALL",
            "SSL_CERT_FILE",
            "SSL_CERT_DIR",
        )
        env = {key: os.environ[key] for key in keys if key in os.environ}
        src_path = str(Path(__file__).resolve().parents[2])
        env["PYTHONPATH"] = os.pathsep.join(
            filter(None, [src_path, os.environ.get("PYTHONPATH", "")])
        )
        env["PYTHONIOENCODING"] = "utf-8"
        env["LOG_LEVEL"] = settings.log_level
        return env

    async def _run_parser(self, sources: list[JSONDict]) -> list[JSONDict]:
        result = await run_json_process(
            "jersey.game_news_parser",
            "fetch",
            {"sources": sources},
            timeout_seconds=float(settings.game_news_parser_timeout_seconds),
            env=self._parser_environment(),
        )
        raw = result.get("articles")
        if result.get("schema_version") != 1 or not isinstance(raw, list):
            raise ProcessExecutionError("Game News parser returned an unsupported JSON contract")
        return [item for item in raw if _is_dict(item)]

    async def _scheduled_tick(self) -> None:
        now = datetime.now(UTC)
        local_now = now.astimezone(MOSCOW)
        async with get_session() as session:
            state = await session.get(GameNewsSchedulerState, 1)
            if state is None:
                state = GameNewsSchedulerState(id=1)
                session.add(state)
                await session.commit()
                await session.refresh(state)
            last_regular = _as_utc(state.last_regular_at)
            regular_due = last_regular is None or now - last_regular >= timedelta(hours=4)
            daily_due = (
                local_now.hour * 60 + local_now.minute >= 3 * 60 + 15
                and state.last_daily_moscow_date != local_now.date().isoformat()
            )
        if regular_due or daily_due:
            log.info(
                "Game News scheduled run: regular_due=%s daily_0315_moscow_due=%s",
                regular_due,
                daily_due,
            )
            await self.poll_once(
                schedule_regular=regular_due,
                schedule_daily=daily_due,
            )

    async def poll_once(
        self,
        *,
        force: bool = False,
        schedule_regular: bool = False,
        schedule_daily: bool = False,
    ) -> bool:
        if self._poll_lock.locked():
            log.warning("Game News run skipped: another cycle is active")
            return False
        async with self._poll_lock:
            if force:
                import time

                now_mono = time.monotonic()
                if self._last_force_at is not None and now_mono - self._last_force_at < 60:
                    log.warning("Game News Force rejected: cooldown is active")
                    return False
                self._last_force_at = now_mono

            async with get_session() as session:
                source_rows = (
                    await session.exec(
                        select(GameNewsSource).where(GameNewsSource.enabled == True)  # noqa: E712
                    )
                ).all()
                sources: list[JSONDict] = [
                    {
                        "id": row.id,
                        "guild_id": row.guild_id,
                        "game": row.game,
                        "provider": row.provider,
                        "app_id": row.app_id,
                        "channel_id": row.channel_id,
                        "role_id": row.role_id,
                        "created_at": row.created_at.isoformat(),
                    }
                    for row in source_rows
                ]
            if not sources:
                log.info("Game News: no enabled sources configured")
                return False
            try:
                articles = await self._run_parser(sources)
            except (TimeoutError, ProcessExecutionError, OSError):
                log.exception("Independent Game News parser failed")
                return False

            source_by_app: dict[int, list[JSONDict]] = {}
            for source in sources:
                source_by_app.setdefault(int(source["app_id"]), []).append(source)
            published = 0
            for source in sources:
                source_articles = [
                    article
                    for article in articles
                    if article.get("app_id") == source["app_id"]
                ]
                for article in await self._select_source_articles(source, source_articles):
                    if await self._deliver(source, article):
                        published += 1

            async with get_session() as session:
                state = await session.get(GameNewsSchedulerState, 1)
                if state is None:
                    state = GameNewsSchedulerState(id=1)
                    session.add(state)
                if schedule_regular or schedule_daily or not force:
                    state.last_regular_at = datetime.now(UTC)
                if schedule_daily:
                    state.last_daily_moscow_date = datetime.now(MOSCOW).date().isoformat()
                session.add(state)
                await session.commit()
            log.info(
                "Game News cycle complete: articles=%d published=%d force=%s",
                len(articles),
                published,
                force,
            )
            return True

    async def _select_source_articles(
        self,
        source: JSONDict,
        articles: list[JSONDict],
    ) -> list[JSONDict]:
        """Deliver all new articles and, on first contact only, the newest historical one."""
        created_at = datetime.fromisoformat(str(source["created_at"]))
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=UTC)
        cutoff = int(created_at.timestamp()) - 120
        async with get_session() as session:
            previous_delivery = (
                await session.exec(
                    select(GameNewsDelivery.id)
                    .where(GameNewsDelivery.guild_id == int(source["guild_id"]))
                    .where(GameNewsDelivery.source_id == int(source["id"]))
                    .limit(1)
                )
            ).first()
        selected = _select_articles_for_delivery(
            articles,
            cutoff,
            has_previous_delivery=previous_delivery is not None,
        )
        if previous_delivery is None and any(
            int(item["published_at"]) < cutoff for item in selected
        ):
            log.info(
                "Game News first-run backfill: selected one latest historical article "
                "for source_id=%s",
                source["id"],
            )
        return selected

    async def _deliver(self, source: JSONDict, article: JSONDict) -> bool:
        source_id = int(source["id"])
        guild_id = int(source["guild_id"])
        article_id = str(article.get("id") or "")
        if not article_id:
            return False
        async with get_session() as session:
            existing = (
                await session.exec(
                    select(GameNewsDelivery).where(
                        GameNewsDelivery.guild_id == guild_id,
                        GameNewsDelivery.source_id == source_id,
                        GameNewsDelivery.article_id == article_id,
                    )
                )
            ).first()
            if existing is not None:
                return False
        channel_id = int(source["channel_id"])
        channel = self.bot.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(channel_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                log.warning("Game News destination unavailable: channel_id=%s", channel_id)
                return False
        if not isinstance(channel, discord.TextChannel):
            log.warning("Game News destination is not a text channel: channel_id=%s", channel_id)
            return False
        guild = self.bot.get_guild(guild_id)
        embed = create_game_news_embed(article, str(source["game"]), guild, self.bot)
        role_id = source.get("role_id")
        role = guild.get_role(int(role_id)) if guild and role_id else None
        content = role.mention if role is not None else None
        allowed_mentions = discord.AllowedMentions(roles=[role] if role else [])
        try:
            message = await channel.send(
                content=content,
                embed=embed,
                allowed_mentions=allowed_mentions,
            )
        except (discord.Forbidden, discord.HTTPException):
            log.exception("Failed to publish official game news to channel_id=%s", channel_id)
            return False

        # Pin the new announcement first. Only replace previous Jersey Game News pins
        # after the new message was successfully pinned, so a pin-limit/permission error
        # never leaves the channel without its current announcement.
        try:
            await message.pin(reason="Jersey Game News: актуальная официальная новость")
        except (discord.Forbidden, discord.HTTPException):
            log.exception(
                "Published Game News message could not be pinned: channel_id=%s message_id=%s",
                channel_id,
                message.id,
            )
        else:
            bot_user_id = self.bot.user.id if self.bot.user is not None else None
            try:
                pinned_messages = await channel.pins()
                for pinned in pinned_messages:
                    if pinned.id == message.id or pinned.author.id != bot_user_id:
                        continue
                    if any(
                        embed.footer.text.startswith("Jersey • News •")
                        for embed in pinned.embeds
                        if embed.footer.text
                    ):
                        await pinned.unpin(reason="Jersey Game News: замена актуальной новости")
            except (discord.Forbidden, discord.HTTPException):
                log.exception(
                    "Could not replace previous Jersey Game News pin in channel_id=%s",
                    channel_id,
                )

        async with get_session() as session:
            session.add(
                GameNewsDelivery(
                    guild_id=guild_id,
                    source_id=source_id,
                    article_id=article_id,
                    message_id=message.id,
                )
            )
            try:
                await session.commit()
            except IntegrityError:
                await session.rollback()
                log.info("Duplicate Game News delivery suppressed: %s", article_id)
                return False
        log.info("Published official game news %s for %s", article_id, source["game"])
        return True

    @news_group.command(name="add", description="Добавить официальный источник новостей игры")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.check(is_guild_admin)
    @app_commands.describe(
        game="Название игры, которое будет показано в новостном Embed",
        app_id="Steam AppID (например, Dota 2 — 570)",
        channel="Канал для официальных публикаций",
        role="Роль, которую нужно упоминать при выходе новости",
    )
    async def add_source(
        self,
        interaction: discord.Interaction,
        game: app_commands.Range[str, 2, 50],
        app_id: app_commands.Range[int, 1, 4294967295],
        channel: discord.TextChannel,
        role: discord.Role | None = None,
    ) -> None:
        if interaction.guild is None:
            return
        game_name = str(game).strip()
        async with get_session() as session:
            existing = (
                await session.exec(
                    select(GameNewsSource).where(
                        GameNewsSource.guild_id == interaction.guild.id,
                        GameNewsSource.provider == "steam",
                        GameNewsSource.app_id == int(app_id),
                    )
                )
            ).first()
            if existing is not None:
                await interaction.response.send_message(
                    embed=create_embed(
                        "ИСТОЧНИК УЖЕ ДОБАВЛЕН",
                        f"Steam AppID **{app_id}** уже настроен как **{existing.game}**.",
                        interaction.guild,
                        bot=self.bot,
                    ),
                    ephemeral=True,
                )
                return
            source = GameNewsSource(
                guild_id=interaction.guild.id,
                game=game_name,
                provider="steam",
                app_id=int(app_id),
                channel_id=channel.id,
                role_id=role.id if role else None,
            )
            session.add(source)
            await session.commit()
            await session.refresh(source)
        embed = create_embed(
            "GAME NEWS • ИСТОЧНИК ДОБАВЛЕН",
            f"Официальные новости **{game_name}** теперь отслеживаются через Steam.",
            interaction.guild,
            bot=self.bot,
        )
        embed.add_field(name="Steam AppID", value=f"`{app_id}`", inline=True)
        embed.add_field(name="Канал", value=channel.mention, inline=True)
        embed.add_field(name="Роль", value=role.mention if role else "Не настроена", inline=True)
        embed.add_field(
            name="Расписание",
            value="Каждые 4 часа • ежедневно в 03:15 МСК",
            inline=False,
        )
        embed.set_footer(text="Jersey • Systems")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @news_group.command(
        name="list", description="Показать настроенные источники официальных новостей"
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.check(is_guild_admin)
    async def list_sources(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            return
        async with get_session() as session:
            sources = (
                await session.exec(
                    select(GameNewsSource).where(GameNewsSource.guild_id == interaction.guild.id)
                )
            ).all()
        embed = create_embed(
            "GAME NEWS • ИСТОЧНИКИ",
            "Список официальных игровых новостных лент этого сервера.",
            interaction.guild,
            bot=self.bot,
        )
        if not sources:
            embed.description = "Источников пока нет. Добавьте первый через `/news add`."
        for source in sources[:20]:
            channel = f"<#{source.channel_id}>"
            role = f"<@&{source.role_id}>" if source.role_id else "без роли"
            status = "🟢 Включён" if source.enabled else "⚫ Отключён"
            embed.add_field(
                name=f"{source.id} • {source.game}",
                value=f"Steam AppID: `{source.app_id}`\nКанал: {channel}\nРоль: {role}\n{status}",
                inline=False,
            )
        embed.set_footer(text=f"Jersey • Systems  ·  {len(sources)} источник(ов)")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @news_group.command(name="remove", description="Удалить источник официальных новостей")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.check(is_guild_admin)
    async def remove_source(
        self,
        interaction: discord.Interaction,
        source_id: app_commands.Range[int, 1, 2147483647],
    ) -> None:
        if interaction.guild is None:
            return
        async with get_session() as session:
            source = await session.get(GameNewsSource, int(source_id))
            if source is None or source.guild_id != interaction.guild.id:
                await interaction.response.send_message(
                    embed=create_embed(
                        "ИСТОЧНИК НЕ НАЙДЕН",
                        "Проверьте ID через `/news list`.",
                        interaction.guild,
                        bot=self.bot,
                    ),
                    ephemeral=True,
                )
                return
            name = source.game
            await session.delete(source)
            await session.commit()
        await interaction.response.send_message(
            embed=create_embed(
                "GAME NEWS • ИСТОЧНИК УДАЛЁН",
                f"Источник **{name}** удалён вместе с историей его доставок.",
                interaction.guild,
                bot=self.bot,
            ),
            ephemeral=True,
        )

    @news_group.command(name="edit", description="Изменить канал и роль источника")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.check(is_guild_admin)
    async def edit_source(
        self,
        interaction: discord.Interaction,
        source_id: app_commands.Range[int, 1, 2147483647],
        channel: discord.TextChannel,
        role: discord.Role | None = None,
    ) -> None:
        if interaction.guild is None:
            return
        async with get_session() as session:
            source = await session.get(GameNewsSource, int(source_id))
            if source is None or source.guild_id != interaction.guild.id:
                await interaction.response.send_message(
                    embed=create_embed(
                        "ИСТОЧНИК НЕ НАЙДЕН",
                        "Проверьте ID через /news list.",
                        interaction.guild,
                        bot=self.bot,
                    ),
                    ephemeral=True,
                )
                return
            source.channel_id = channel.id
            source.role_id = role.id if role else None
            session.add(source)
            await session.commit()
        embed = create_embed(
            "GAME NEWS • НАСТРОЙКИ ОБНОВЛЕНЫ",
            f"Настройки источника **{source.game}** сохранены.",
            interaction.guild,
            bot=self.bot,
        )
        embed.add_field(name="Канал", value=channel.mention, inline=True)
        embed.add_field(name="Роль", value=role.mention if role else "Без упоминания", inline=True)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @news_group.command(name="toggle", description="Включить или отключить источник")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.check(is_guild_admin)
    async def toggle_source(
        self,
        interaction: discord.Interaction,
        source_id: app_commands.Range[int, 1, 2147483647],
    ) -> None:
        if interaction.guild is None:
            return
        async with get_session() as session:
            source = await session.get(GameNewsSource, int(source_id))
            if source is None or source.guild_id != interaction.guild.id:
                await interaction.response.send_message(
                    embed=create_embed(
                        "ИСТОЧНИК НЕ НАЙДЕН",
                        "Проверьте ID через /news list.",
                        interaction.guild,
                        bot=self.bot,
                    ),
                    ephemeral=True,
                )
                return
            source.enabled = not source.enabled
            enabled = source.enabled
            game = source.game
            session.add(source)
            await session.commit()
        embed = create_embed(
            "GAME NEWS • ИСТОЧНИК ОБНОВЛЁН",
            f"Источник **{game}** теперь {'включён' if enabled else 'отключён'}.",
            interaction.guild,
            bot=self.bot,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @news_group.command(
        name="force", description="Немедленно проверить официальные игровые новости"
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.check(is_guild_admin)
    async def force(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        started = await self.poll_once(force=True)
        if started:
            embed = create_embed(
                "GAME NEWS • FORCE",
                "✅ Принудительная проверка завершена. Новые официальные публикации отправлены в настроенные каналы.",
                interaction.guild,
                bot=self.bot,
            )
        else:
            embed = create_embed(
                "GAME NEWS • ПРОВЕРКА НЕ ЗАПУЩЕНА",
                "Нет активных источников, другой цикл уже выполняется либо действует ограничение Force.",
                interaction.guild,
                bot=self.bot,
            )
        await interaction.followup.send(embed=embed, ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(GameNewsCog(bot))

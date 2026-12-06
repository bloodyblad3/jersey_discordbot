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
    selected = [article for article in valid if int(article["published_at"]) >= cutoff]
    if not has_previous_delivery:
        historical = [article for article in valid if int(article["published_at"]) < cutoff]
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
                    article for article in articles if article.get("app_id") == source["app_id"]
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

        # Keep every official announcement pinned as a permanent channel archive.
        # A newer article must never unpin an older one.
        try:
            await message.pin(reason="Jersey Game News: официальная новость")
        except (discord.Forbidden, discord.HTTPException):
            log.exception(
                "Published Game News message could not be pinned: channel_id=%s message_id=%s",
                channel_id,
                message.id,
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
            "Game News • Источник добавлен",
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
            "Game News • Источники",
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
                "Game News • Источник удалён",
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
            "Game News • Настройки обновлены",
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
            "Game News • Источник обновлён",
            f"Источник **{game}** теперь {'включён' if enabled else 'отключён'}.",
            interaction.guild,
            bot=self.bot,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @news_group.command(name="panel", description="Открыть панель управления Game News")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.check(is_guild_admin)
    async def panel(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            return
        view = await GameNewsDashboardView.create(self, interaction.guild.id, interaction.user.id)
        await interaction.response.send_message(
            embed=await view.make_embed(),
            view=view,
            ephemeral=True,
        )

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
                "Game News • Force",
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


class GameNewsDashboardView(discord.ui.View):
    def __init__(
        self,
        cog: GameNewsCog,
        guild_id: int,
        owner_id: int,
        section: str = "overview",
    ) -> None:
        super().__init__(timeout=600)
        self.cog = cog
        self.guild_id = guild_id
        self.owner_id = owner_id
        self.section = section

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if (
            interaction.guild_id != self.guild_id
            or interaction.user.id != self.owner_id
            or not is_guild_admin(interaction)
        ):
            await interaction.response.send_message("Доступ к панели запрещён.", ephemeral=True)
            return False
        return True

    @classmethod
    async def create(
        cls,
        cog: GameNewsCog,
        guild_id: int,
        owner_id: int,
        section: str = "overview",
    ) -> GameNewsDashboardView:
        return cls(cog, guild_id, owner_id, section)

    async def make_embed(self) -> discord.Embed:
        async with get_session() as session:
            sources = (
                await session.exec(
                    select(GameNewsSource)
                    .where(GameNewsSource.guild_id == self.guild_id)
                    .order_by(GameNewsSource.game)
                )
            ).all()
            state = await session.get(GameNewsSchedulerState, 1)

        enabled = sum(1 for source in sources if source.enabled)
        last = _as_utc(state.last_regular_at) if state else None
        guild = self.cog.bot.get_guild(self.guild_id)
        titles = {
            "overview": "Game News • Панель управления",
            "sources": "Game News • Источники",
            "diagnostics": "Game News • Диагностика",
        }
        embed = create_embed(
            titles.get(self.section, titles["overview"]),
            guild=guild,
            bot=self.cog.bot,
        )

        if self.section == "overview":
            embed.description = (
                "Отслеживание официальных новостей игр из Steam. "
                "Настройки Game News независимы от Reddit.\n\n"
                "**Расписание**\n"
                "• Автоматическая проверка каждые 4 часа\n"
                "• Обязательная ежедневная проверка в 03:15 по Москве\n\n"
                "**Публикации**\n"
                "Новые новости отправляются в выбранный канал и закрепляются. "
                "Предыдущие закрепления не снимаются."
            )
            embed.add_field(
                name="Источники",
                value=f"Всего: **{len(sources)}**\nАктивно: **{enabled}**\n"
                f"Отключено: **{len(sources) - enabled}**",
                inline=True,
            )
            embed.add_field(
                name="Последняя проверка",
                value=discord.utils.format_dt(last, style="R") if last else "Ожидает запуска",
                inline=True,
            )
            embed.add_field(
                name="Следующий обязательный запуск",
                value="Ежедневно в **03:15 МСК**",
                inline=False,
            )
        elif self.section == "sources":
            embed.description = (
                "Игры, для которых включён сбор официальных новостей. "
                "Выберите источник в меню ниже, чтобы изменить его настройки."
            )
            if not sources:
                embed.description += "\n\nИсточников пока нет. Нажмите «Добавить игру»."
            for source in sources[:20]:
                channel = guild.get_channel(source.channel_id) if guild else None
                destination = channel.mention if channel else "Канал недоступен"
                role = f"<@&{source.role_id}>" if source.role_id else "Без роли"
                status = "🟢 Включён" if source.enabled else "⚫ Отключён"
                embed.add_field(
                    name=f"{source.game} · {status}",
                    value=f"AppID: `{source.app_id}`\nКанал: {destination}\nРоль: {role}",
                    inline=True,
                )
            if len(sources) > 20:
                embed.set_footer(text=f"Показано 20 из {len(sources)} источников")
        elif self.section == "diagnostics":
            embed.description = (
                "Состояние отдельного официального новостного парсера. "
                "Он работает независимо от Reddit и запускается отдельным процессом."
            )
            embed.add_field(
                name="Планировщик",
                value="🟢 Активен" if self.cog.scheduler.is_running() else "🔴 Не запущен",
                inline=True,
            )
            embed.add_field(
                name="Цикл проверки",
                value="🟢 Свободен" if not self.cog._poll_lock.locked() else "🟡 Выполняется",
                inline=True,
            )
            embed.add_field(
                name="Steam",
                value=f"Настроено AppID: **{len(sources)}**\nАктивных источников: **{enabled}**",
                inline=True,
            )
        embed.set_footer(text="Jersey • Systems")
        return embed

    @discord.ui.button(label="Обзор", style=discord.ButtonStyle.primary, row=0, emoji="🏠")
    async def overview(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if await self.interaction_check(interaction):
            self.section = "overview"
            await interaction.response.edit_message(embed=await self.make_embed(), view=self)

    @discord.ui.button(label="Источники", style=discord.ButtonStyle.secondary, row=0, emoji="📰")
    async def sources(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self.interaction_check(interaction):
            return
        view = await GameNewsSourcesView.create(self.cog, self.guild_id, self.owner_id)
        await interaction.response.edit_message(embed=await view.make_embed(), view=view)

    @discord.ui.button(
        label="Диагностика", style=discord.ButtonStyle.secondary, row=0, emoji="🩺"
    )
    async def diagnostics(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if await self.interaction_check(interaction):
            self.section = "diagnostics"
            await interaction.response.edit_message(embed=await self.make_embed(), view=self)

    @discord.ui.button(label="Добавить игру", style=discord.ButtonStyle.success, row=1, emoji="➕")
    async def add_game(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if await self.interaction_check(interaction):
            await interaction.response.send_modal(GameNewsAddModal(self.cog, self.guild_id))

    @discord.ui.button(
        label="Force • Проверить сейчас", style=discord.ButtonStyle.primary, row=1, emoji="🔄"
    )
    async def force(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.interaction_check(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        started = await self.cog.poll_once(force=True)
        text = (
            "Проверка завершена. Новые статьи отправлены в настроенные каналы."
            if started
            else "Проверка не запущена: нет активных источников, цикл уже выполняется или действует cooldown."
        )
        await interaction.followup.send(
            embed=create_embed(
                "Game News • Принудительная проверка",
                text,
                interaction.guild,
                bot=self.cog.bot,
            ),
            ephemeral=True,
        )


class GameNewsSourcesView(discord.ui.View):
    def __init__(self, cog: GameNewsCog, guild_id: int, owner_id: int) -> None:
        super().__init__(timeout=600)
        self.cog = cog
        self.guild_id = guild_id
        self.owner_id = owner_id
        self.selected_id: int | None = None
        self.selector = discord.ui.Select(
            placeholder="Выберите источник", min_values=1, max_values=1
        )
        self.selector.callback = self._selected
        self.add_item(self.selector)

    @classmethod
    async def create(cls, cog: GameNewsCog, guild_id: int, owner_id: int) -> GameNewsSourcesView:
        view = cls(cog, guild_id, owner_id)
        async with get_session() as session:
            sources = (
                await session.exec(
                    select(GameNewsSource).where(GameNewsSource.guild_id == guild_id)
                )
            ).all()
        view.selector.options = [
            discord.SelectOption(
                label=f"{source.game[:75]} · #{source.id}",
                value=str(source.id),
                description=f"AppID {source.app_id} · {'Активен' if source.enabled else 'Отключён'}",
            )
            for source in sources[:25]
        ]
        if not sources:
            view.selector.options = [
                discord.SelectOption(label="Нет добавленных источников", value="__none__")
            ]
            view.selector.placeholder = "Нет добавленных источников"
            view.selector.disabled = True
        return view

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if (
            interaction.guild_id != self.guild_id
            or interaction.user.id != self.owner_id
            or not is_guild_admin(interaction)
        ):
            await interaction.response.send_message("Доступ к панели запрещён.", ephemeral=True)
            return False
        return True

    async def make_embed(self) -> discord.Embed:
        async with get_session() as session:
            sources = (
                await session.exec(
                    select(GameNewsSource).where(GameNewsSource.guild_id == self.guild_id)
                )
            ).all()
        embed = create_embed(
            "GAME NEWS • ИСТОЧНИКИ",
            "Выберите источник в списке, чтобы включить, отключить или удалить его.",
            self.cog.bot.get_guild(self.guild_id),
            bot=self.cog.bot,
        )
        if not sources:
            embed.description = "Источников пока нет. Нажмите «Добавить игру» в главной панели."
        for source in sources[:20]:
            role = f"<@&{source.role_id}>" if source.role_id else "Без роли"
            embed.add_field(
                name=f"#{source.id} · {source.game}",
                value=f"AppID: {source.app_id} · Канал: <#{source.channel_id}>\\nРоль: {role} · {'🟢 Включён' if source.enabled else '⚫ Отключён'}",
                inline=False,
            )
        embed.set_footer(text=f"Jersey • Systems  ·  {len(sources)} источник(ов)")
        return embed

    async def _selected(self, interaction: discord.Interaction) -> None:
        if not await self.interaction_check(interaction):
            return
        self.selected_id = int(self.selector.values[0])
        async with get_session() as session:
            source = await session.get(GameNewsSource, self.selected_id)
        if source is None or source.guild_id != self.guild_id:
            await interaction.response.send_message(
                "Источник больше не существует.", ephemeral=True
            )
            return
        role = f"<@&{source.role_id}>" if source.role_id else "Без роли"
        embed = create_embed(
            f"Game News • {source.game}",
            f"Steam AppID: {source.app_id}\\nКанал: <#{source.channel_id}>\\nРоль: {role}\\n"
            f"Состояние: {'🟢 Включён' if source.enabled else '⚫ Отключён'}",
            interaction.guild,
            bot=self.cog.bot,
        )
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="Вкл. / Выкл.", style=discord.ButtonStyle.primary, row=1)
    async def toggle(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self.interaction_check(interaction):
            return
        if self.selected_id is None:
            await interaction.response.send_message("Сначала выберите источник.", ephemeral=True)
            return
        async with get_session() as session:
            source = await session.get(GameNewsSource, self.selected_id)
            if source is None or source.guild_id != self.guild_id:
                await interaction.response.send_message("Источник не найден.", ephemeral=True)
                return
            source.enabled = not source.enabled
            session.add(source)
            await session.commit()
            status = "включён" if source.enabled else "отключён"
            name = source.game
        await interaction.response.send_message(f"Источник **{name}** {status}.", ephemeral=True)

    @discord.ui.button(label="Удалить", style=discord.ButtonStyle.danger, row=1)
    async def remove(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self.interaction_check(interaction):
            return
        if self.selected_id is None:
            await interaction.response.send_message("Сначала выберите источник.", ephemeral=True)
            return
        async with get_session() as session:
            source = await session.get(GameNewsSource, self.selected_id)
            if source is None or source.guild_id != self.guild_id:
                await interaction.response.send_message("Источник не найден.", ephemeral=True)
                return
            name = source.game
            await session.delete(source)
            await session.commit()
        self.selected_id = None
        await interaction.response.send_message(f"Источник **{name}** удалён.", ephemeral=True)

    @discord.ui.button(
        label="Изменить канал / роль", style=discord.ButtonStyle.secondary, row=2, emoji="⚙️"
    )
    async def edit_destination(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.interaction_check(interaction):
            return
        if self.selected_id is None:
            await interaction.response.send_message("Сначала выберите источник.", ephemeral=True)
            return
        async with get_session() as session:
            source = await session.get(GameNewsSource, self.selected_id)
        if source is None or source.id is None or source.guild_id != self.guild_id:
            await interaction.response.send_message("Источник не найден.", ephemeral=True)
            return
        await interaction.response.send_message(
            f"Изменение назначения для **{source.game}**. Выберите новый канал и роль.",
            view=GameNewsEditDestinationView(self.cog, self.guild_id, source.id),
            ephemeral=True,
        )

    @discord.ui.button(label="Назад", style=discord.ButtonStyle.secondary, row=1, emoji="↩️")
    async def back(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if await self.interaction_check(interaction):
            view = GameNewsDashboardView(self.cog, self.guild_id, self.owner_id)
            await interaction.response.edit_message(embed=await view.make_embed(), view=view)


class GameNewsAddModal(discord.ui.Modal, title="Добавить игру в Game News"):
    game = discord.ui.TextInput(label="Название игры", placeholder="Dota 2", max_length=50)
    app_id = discord.ui.TextInput(label="Steam AppID", placeholder="570", max_length=10)

    def __init__(self, cog: GameNewsCog, guild_id: int) -> None:
        super().__init__(timeout=300)
        self.cog = cog
        self.guild_id = guild_id

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None or interaction.guild.id != self.guild_id:
            return
        game = str(self.game.value).strip()
        raw_id = str(self.app_id.value).strip()
        if not raw_id.isdigit() or not 1 <= int(raw_id) <= 4294967295:
            await interaction.response.send_message(
                "Укажите корректный Steam AppID.", ephemeral=True
            )
            return
        async with get_session() as session:
            existing = (
                await session.exec(
                    select(GameNewsSource).where(
                        GameNewsSource.guild_id == self.guild_id,
                        GameNewsSource.provider == "steam",
                        GameNewsSource.app_id == int(raw_id),
                    )
                )
            ).first()
        if existing:
            await interaction.response.send_message(
                f"Этот AppID уже добавлен как {existing.game}.", ephemeral=True
            )
            return
        await interaction.response.send_message(
            "Выберите канал новостей и необязательную роль.",
            view=GameNewsDestinationView(self.cog, self.guild_id, game, int(raw_id)),
            ephemeral=True,
        )


class GameNewsDestinationView(discord.ui.View):
    def __init__(self, cog: GameNewsCog, guild_id: int, game: str, app_id: int) -> None:
        super().__init__(timeout=300)
        self.cog = cog
        self.guild_id = guild_id
        self.game = game
        self.app_id = app_id
        self.channel_select = discord.ui.ChannelSelect(
            channel_types=[discord.ChannelType.text],
            placeholder="Канал для новостей",
            min_values=1,
            max_values=1,
            row=0,
        )
        self.role_select = discord.ui.RoleSelect(
            placeholder="Роль для упоминания (необязательно)",
            min_values=0,
            max_values=1,
            row=1,
        )
        self.add_item(self.channel_select)
        self.add_item(self.role_select)

    @discord.ui.button(label="Сохранить источник", style=discord.ButtonStyle.success, row=2)
    async def save(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if (
            interaction.guild is None
            or interaction.guild.id != self.guild_id
            or not is_guild_admin(interaction)
        ):
            await interaction.response.send_message("Доступ запрещён.", ephemeral=True)
            return
        if not self.channel_select.values:
            await interaction.response.send_message("Сначала выберите канал.", ephemeral=True)
            return
        channel = self.channel_select.values[0]
        role = self.role_select.values[0] if self.role_select.values else None
        if not isinstance(channel, discord.TextChannel):
            await interaction.response.send_message("Выберите текстовый канал.", ephemeral=True)
            return
        async with get_session() as session:
            existing = (
                await session.exec(
                    select(GameNewsSource).where(
                        GameNewsSource.guild_id == self.guild_id,
                        GameNewsSource.provider == "steam",
                        GameNewsSource.app_id == self.app_id,
                    )
                )
            ).first()
            if existing:
                await interaction.response.send_message("Этот AppID уже добавлен.", ephemeral=True)
                return
            session.add(
                GameNewsSource(
                    guild_id=self.guild_id,
                    game=self.game,
                    provider="steam",
                    app_id=self.app_id,
                    channel_id=channel.id,
                    role_id=role.id if role else None,
                )
            )
            await session.commit()
        embed = create_embed(
            "GAME NEWS • ИСТОЧНИК ДОБАВЛЕН",
            f"**{self.game}** теперь отслеживается через Steam.\\n"
            f"Канал: {channel.mention}\\nРоль: {role.mention if role else 'Без упоминания'}",
            interaction.guild,
            bot=self.cog.bot,
        )
        await interaction.response.edit_message(embed=embed, view=None)


class GameNewsEditDestinationView(discord.ui.View):
    def __init__(self, cog: GameNewsCog, guild_id: int, source_id: int) -> None:
        super().__init__(timeout=300)
        self.cog = cog
        self.guild_id = guild_id
        self.source_id = source_id
        self.channel_select = discord.ui.ChannelSelect(
            channel_types=[discord.ChannelType.text],
            placeholder="Новый канал публикаций",
            min_values=1,
            max_values=1,
            row=0,
        )
        self.role_select = discord.ui.RoleSelect(
            placeholder="Новая роль (необязательно)",
            min_values=0,
            max_values=1,
            row=1,
        )
        self.add_item(self.channel_select)
        self.add_item(self.role_select)

    @discord.ui.button(label="Сохранить", style=discord.ButtonStyle.success, row=2)
    async def save(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if (
            interaction.guild is None
            or interaction.guild.id != self.guild_id
            or not is_guild_admin(interaction)
        ):
            await interaction.response.send_message("Доступ запрещён.", ephemeral=True)
            return
        if not self.channel_select.values:
            await interaction.response.send_message("Выберите текстовый канал.", ephemeral=True)
            return
        channel = self.channel_select.values[0]
        role = self.role_select.values[0] if self.role_select.values else None
        if not isinstance(channel, discord.TextChannel):
            await interaction.response.send_message("Выберите текстовый канал.", ephemeral=True)
            return
        async with get_session() as session:
            source = await session.get(GameNewsSource, self.source_id)
            if source is None or source.guild_id != self.guild_id:
                await interaction.response.send_message(
                    "Источник больше не существует.", ephemeral=True
                )
                return
            source.channel_id = channel.id
            source.role_id = role.id if role else None
            name = source.game
            session.add(source)
            await session.commit()
        await interaction.response.edit_message(
            content=(
                f"Настройки **{name}** обновлены. Канал: {channel.mention}; "
                f"роль: {role.mention if role else 'без роли'}."
            ),
            view=None,
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(GameNewsCog(bot))

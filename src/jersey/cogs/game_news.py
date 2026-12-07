from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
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
from jersey.services.process import (
    ProcessExecutionError,
    build_child_process_environment,
    run_json_process,
)
from jersey.utils.embeds import create_embed, create_game_news_embed

log = logging.getLogger(__name__)
MOSCOW = ZoneInfo("Europe/Moscow")
JSONDict = dict[str, Any]


def _is_dict(value: object) -> TypeGuard[JSONDict]:
    return isinstance(value, dict) and all(isinstance(key, str) for key in value)


def _component_selected_id(data: object) -> int | None:
    """Read a selected snowflake from the raw component interaction payload."""
    if not isinstance(data, dict):
        return None
    values = data.get("values")
    if not isinstance(values, list) or not values:
        return None
    try:
        return int(values[0])
    except (TypeError, ValueError):
        return None


def validate_game_news_source_input(
    game: str, provider: str, raw_app_id: str
) -> tuple[str, str, int]:
    """Validate and canonicalize user input before creating a Game News source."""
    game_name = game.strip()
    normalized_provider = provider.strip().casefold()
    app_id_text = raw_app_id.strip()

    if normalized_provider not in {"", "steam", "epic"}:
        raise ValueError("Источник должен быть **steam** или **epic**.")

    # Fortnite is not distributed through Steam: recognize it even when the
    # provider field is left blank or still says Steam.
    if game_name.casefold() == "fortnite":
        if app_id_text:
            raise ValueError(
                "Fortnite подключается через Epic Games. Удалите Steam AppID и "
                "оставьте источник пустым или укажите **epic**."
            )
        return "Fortnite", "epic", 0

    if normalized_provider == "steam":
        if not game_name:
            raise ValueError("Укажите название игры Steam, например **Dota 2**.")
        if not app_id_text.isdigit() or not 1 <= int(app_id_text) <= 4294967295:
            raise ValueError(
                "Для Steam нужен числовой **AppID** от 1 до 4294967295. "
                "Его можно найти на странице игры в Steam."
            )
        return game_name, normalized_provider, int(app_id_text)

    if normalized_provider == "epic":
        if game_name:
            raise ValueError(
                "Через Epic Games сейчас доступен только **Fortnite**. "
                "Очистите поле названия или укажите Fortnite."
            )
        if app_id_text:
            raise ValueError(
                "Для Fortnite через Epic Games AppID не нужен. Оставьте поле Steam AppID пустым."
            )
        return "Fortnite", "epic", 0

    raise ValueError(
        "Укажите **steam** для игры из Steam или **epic** для Fortnite. "
        "Если указать Fortnite в названии, источник определится автоматически."
    )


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

    async def _run_parser(self, sources: list[JSONDict]) -> list[JSONDict]:
        result = await run_json_process(
            "jersey.parsers.game_news",
            "fetch",
            {"sources": sources},
            timeout_seconds=float(settings.game_news_parser_timeout_seconds),
            env=build_child_process_environment(
                {
                    "LOG_LEVEL": settings.log_level,
                    "FORTNITE_NEWS_LOCALE": settings.fortnite_news_locale,
                }
            ),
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
                        "game": "Fortnite" if row.provider == "epic" else row.game,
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

            published = 0
            for source in sources:
                source_provider = str(source.get("provider") or "steam").casefold()
                source_articles = [
                    article
                    for article in articles
                    if str(article.get("provider") or "steam").casefold() == source_provider
                    and int(article.get("app_id", 0)) == int(source["app_id"])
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

        delivery_id: int | None = None
        message_id = 0
        created = False
        pending_since: datetime | None = None
        recovered_message: discord.Message | None = None
        async with get_session() as session:
            delivery = (
                await session.exec(
                    select(GameNewsDelivery).where(
                        GameNewsDelivery.guild_id == guild_id,
                        GameNewsDelivery.source_id == source_id,
                        GameNewsDelivery.article_id == article_id,
                    )
                )
            ).first()
            if delivery is None:
                delivery = GameNewsDelivery(
                    guild_id=guild_id,
                    source_id=source_id,
                    article_id=article_id,
                    message_id=0,
                    delivery_status="pending",
                    pinned=False,
                    role_notified=False,
                )
                session.add(delivery)
                try:
                    await session.commit()
                    await session.refresh(delivery)
                    created = True
                except IntegrityError:
                    await session.rollback()
                    log.info("Concurrent Game News delivery claim suppressed: %s", article_id)
                    return False
            delivery_id = delivery.id
            message_id = delivery.message_id
            pending_since = delivery.delivered_at
            if (
                delivery.delivery_status == "published"
                and delivery.pinned
                and delivery.role_notified
            ):
                return False
            if delivery.delivery_status == "pending" and message_id == 0 and not created:
                article_url = str(article.get("url") or "").strip()
                history_checked = False
                if article_url.startswith(("https://", "http://")) and pending_since is not None:
                    try:
                        async for candidate in channel.history(
                            after=pending_since,
                            oldest_first=True,
                            limit=100,
                        ):
                            if (
                                self.bot.user is not None
                                and candidate.author.id == self.bot.user.id
                                and any(embed.url == article_url for embed in candidate.embeds)
                            ):
                                recovered_message = candidate
                                break
                        history_checked = True
                    except (discord.Forbidden, discord.HTTPException):
                        log.exception(
                            "Could not inspect recent messages to recover Game News article %s",
                            article_id,
                        )
                if recovered_message is None:
                    if history_checked:
                        # The send was interrupted before a message appeared in channel history.
                        # Remove the stale claim so the next parser cycle can safely retry.
                        async with get_session() as session:
                            stale = await session.get(GameNewsDelivery, delivery_id)
                            if stale is not None and stale.message_id == 0:
                                await session.delete(stale)
                                await session.commit()
                        log.warning(
                            "Cleared stale Game News claim for article %s; retrying next cycle",
                            article_id,
                        )
                    else:
                        log.error(
                            "Game News delivery %s is pending without a Discord message ID; "
                            "automatic repost is suppressed because history could not be checked",
                            article_id,
                        )
                    return False
                async with get_session() as session:
                    pending = await session.get(GameNewsDelivery, delivery_id)
                    if pending is None:
                        return False
                    pending.message_id = recovered_message.id
                    pending.delivery_status = "published"
                    session.add(pending)
                    await session.commit()
                message_id = recovered_message.id
            pinned = delivery.pinned
            role_notified = delivery.role_notified

        message: discord.Message | None = None
        if created:
            guild = self.bot.get_guild(guild_id)
            embed = create_game_news_embed(article, str(source["game"]), guild, self.bot)
            try:
                message = await channel.send(embed=embed)
            except (discord.Forbidden, discord.NotFound):
                log.exception("Discord rejected Game News publication to channel_id=%s", channel_id)
                async with get_session() as session:
                    pending = await session.get(GameNewsDelivery, delivery_id)
                    if pending is not None and pending.message_id == 0:
                        await session.delete(pending)
                        await session.commit()
                return False
            except discord.HTTPException:
                # The request outcome may be ambiguous; keep the pending claim rather than risk
                # publishing a duplicate on the next parser cycle.
                log.exception(
                    "Game News send outcome is unknown for article %s; duplicate retry suppressed",
                    article_id,
                )
                return False

            # Persist the Discord snowflake immediately, before pinning or role notification.
            async with get_session() as session:
                pending = await session.get(GameNewsDelivery, delivery_id)
                if pending is None:
                    log.error("Game News delivery ledger disappeared after message %s", message.id)
                    return True
                pending.message_id = message.id
                pending.delivery_status = "published"
                session.add(pending)
                await session.commit()
            message_id = message.id
            pinned = False
            role_notified = False
        else:
            message = recovered_message
            if message is None:
                try:
                    message = await channel.fetch_message(message_id)
                except discord.NotFound:
                    log.warning(
                        "Game News message %s for article %s was deleted; duplicate publication "
                        "remains suppressed",
                        message_id,
                        article_id,
                    )
                    return False
                except (discord.Forbidden, discord.HTTPException):
                    log.exception("Could not resume Game News delivery for message %s", message_id)
                    return False

        if message is None or delivery_id is None:
            return False

        if not pinned:
            try:
                await message.pin(reason="Jersey Game News: официальная новость")
            except (discord.Forbidden, discord.HTTPException):
                log.exception(
                    "Published Game News message could not be pinned: channel_id=%s message_id=%s",
                    channel_id,
                    message.id,
                )
                return created
            async with get_session() as session:
                delivery = await session.get(GameNewsDelivery, delivery_id)
                if delivery is not None:
                    delivery.pinned = True
                    session.add(delivery)
                    await session.commit()
            pinned = True

        role_id = source.get("role_id")
        guild = self.bot.get_guild(guild_id)
        role = guild.get_role(int(role_id)) if guild and role_id else None
        if not role_notified:
            if role is None:
                role_notified = True
            else:
                try:
                    await message.reply(
                        content=role.mention,
                        allowed_mentions=discord.AllowedMentions(roles=[role]),
                        mention_author=False,
                    )
                    role_notified = True
                except (discord.Forbidden, discord.HTTPException):
                    log.exception(
                        "Failed to send Game News role reply: channel_id=%s message_id=%s role_id=%s",
                        channel_id,
                        message.id,
                        role.id,
                    )
            if role_notified:
                async with get_session() as session:
                    delivery = await session.get(GameNewsDelivery, delivery_id)
                    if delivery is not None:
                        delivery.role_notified = True
                        session.add(delivery)
                        await session.commit()

        log.info(
            "Game News delivery state: article=%s message_id=%s pinned=%s role_notified=%s",
            article_id,
            message.id,
            pinned,
            role_notified,
        )
        return created

    @app_commands.command(name="news", description="Открыть панель официальных игровых новостей")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.check(is_guild_admin)
    async def news(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            return
        view = await GameNewsDashboardView.create(self, interaction.guild.id, interaction.user.id)
        await interaction.response.send_message(
            embed=await view.make_embed(),
            view=view,
            ephemeral=True,
        )


SOURCES_PER_PAGE = 25


def _source_page_state(total: int, requested_page: int) -> tuple[int, int]:
    """Return a valid zero-based source page and the total number of pages."""
    page_count = max(1, (max(0, total) + SOURCES_PER_PAGE - 1) // SOURCES_PER_PAGE)
    page = min(max(0, requested_page), page_count - 1)
    return page, page_count


class GameNewsView(discord.ui.View):
    """Shared error and timeout handling for interactive Game News panels."""

    async def on_error(
        self,
        interaction: discord.Interaction,
        error: Exception,
        item: discord.ui.Item[Any],
    ) -> None:
        log.error(
            "Game News component failed: %s",
            getattr(item, "custom_id", type(item).__name__),
            exc_info=(type(error), error, error.__traceback__),
        )
        embed = create_embed(
            title="⚠️ Не удалось выполнить действие",
            description="Произошла ошибка при обработке кнопки. Обновите панель командой /news и попробуйте снова.",
            guild=interaction.guild,
        )
        if interaction.response.is_done():
            await interaction.followup.send(embed=embed, ephemeral=True)
        else:
            await interaction.response.send_message(embed=embed, ephemeral=True)

    async def on_timeout(self) -> None:
        for item in self.children:
            if isinstance(
                item,
                (
                    discord.ui.Button,
                    discord.ui.Select,
                    discord.ui.ChannelSelect,
                    discord.ui.RoleSelect,
                ),
            ):
                item.disabled = True
        message = getattr(self, "message", None)
        if isinstance(message, discord.Message):
            try:
                await message.edit(view=self)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                log.debug("Could not disable an expired Game News view", exc_info=True)


class GameNewsDashboardView(GameNewsView):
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
            await interaction.response.send_message(
                embed=create_embed(
                    title="⚠️ Не удалось выполнить действие",
                    description="Доступ к панели запрещён.",
                    guild=interaction.guild,
                ),
                ephemeral=True,
            )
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
                "Отслеживание официальных игровых новостей из Steam и Epic Games. "
                "Настройки Game News независимы от Reddit.\n\n"
                "**Расписание**\n"
                "• Автоматическая проверка каждые 4 часа\n"
                "• Обязательная ежедневная проверка в 03:15 по Москве\n\n"
                "**Публикации**\n"
                "Новые новости отправляются в выбранный канал и закрепляются. "
                "Уведомление выбранной роли приходит отдельным ответом на новость. "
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
                    name=f"{'Fortnite' if source.provider == 'epic' else source.game} · {status}",
                    value=f"Источник: `{source.provider}` · ID: `{source.app_id}`\nКанал: {destination}\nРоль: {role}",
                    inline=True,
                )
            if len(sources) > 20:
                embed.set_footer(text="Jersey • Systems")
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
                name="Источники",
                value=(
                    f"Steam: **{sum(1 for source in sources if source.provider == 'steam')}**\n"
                    f"Epic Games: **{sum(1 for source in sources if source.provider == 'epic')}**\n"
                    f"Активных: **{enabled}**"
                ),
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

    @discord.ui.button(label="Диагностика", style=discord.ButtonStyle.secondary, row=0, emoji="🩺")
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
    async def force(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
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


class GameNewsSourcesView(GameNewsView):
    def __init__(
        self,
        cog: GameNewsCog,
        guild_id: int,
        owner_id: int,
        *,
        page: int = 0,
        selected_id: int | None = None,
    ) -> None:
        super().__init__(timeout=600)
        self.cog = cog
        self.guild_id = guild_id
        self.owner_id = owner_id
        self.page = page
        self.page_count = 1
        self.selected_id = selected_id
        self.notice: str | None = None
        self.selector = discord.ui.Select(
            placeholder="Выберите источник",
            min_values=1,
            max_values=1,
            row=0,
        )
        self.selector.callback = self._selected
        self.add_item(self.selector)

    @classmethod
    async def create(
        cls,
        cog: GameNewsCog,
        guild_id: int,
        owner_id: int,
        *,
        page: int = 0,
        selected_id: int | None = None,
    ) -> GameNewsSourcesView:
        view = cls(cog, guild_id, owner_id, page=page, selected_id=selected_id)
        await view._refresh_components()
        return view

    async def _load_sources(self) -> list[GameNewsSource]:
        async with get_session() as session:
            sources = list(
                (
                    await session.exec(
                        select(GameNewsSource)
                        .where(GameNewsSource.guild_id == self.guild_id)
                        .order_by(GameNewsSource.game)
                    )
                ).all()
            )
        sources.sort(key=lambda source: (source.game.casefold(), source.id or 0))
        return sources

    async def _refresh_components(self) -> list[GameNewsSource]:
        sources = await self._load_sources()
        self.page, self.page_count = _source_page_state(len(sources), self.page)
        start = self.page * SOURCES_PER_PAGE
        page_sources = sources[start : start + SOURCES_PER_PAGE]

        if page_sources:
            self.selector.options = [
                discord.SelectOption(
                    label=f"{source.game[:75]} · #{source.id}",
                    value=str(source.id),
                    description=(
                        f"{source.provider.upper()} · ID {source.app_id} · "
                        f"{'Включён' if source.enabled else 'Отключён'}"
                    ),
                    default=source.id == self.selected_id,
                )
                for source in page_sources
                if source.id is not None
            ]
            self.selector.placeholder = "Выберите источник на этой странице"
            self.selector.disabled = False
        else:
            self.selector.options = [
                discord.SelectOption(label="Нет добавленных источников", value="__none__")
            ]
            self.selector.placeholder = "Нет добавленных источников"
            self.selector.disabled = True

        page_ids = {source.id for source in page_sources}
        if self.selected_id not in page_ids:
            self.selected_id = None
        self.previous_page.disabled = self.page <= 0
        self.next_page.disabled = self.page >= self.page_count - 1
        return sources

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if (
            interaction.guild_id != self.guild_id
            or interaction.user.id != self.owner_id
            or not is_guild_admin(interaction)
        ):
            await interaction.response.send_message(
                embed=create_embed(
                    title="⚠️ Не удалось выполнить действие",
                    description="Доступ к панели запрещён.",
                    guild=interaction.guild,
                ),
                ephemeral=True,
            )
            return False
        return True

    async def make_embed(self) -> discord.Embed:
        sources = await self._load_sources()
        self.page, self.page_count = _source_page_state(len(sources), self.page)
        start = self.page * SOURCES_PER_PAGE
        page_sources = sources[start : start + SOURCES_PER_PAGE]
        selected = next((source for source in sources if source.id == self.selected_id), None)
        if selected is None:
            self.selected_id = None

        guild = self.cog.bot.get_guild(self.guild_id)
        description = (
            "Выберите игру в выпадающем меню, затем используйте кнопки для управления "
            "источником. После каждого изменения список и меню выбора обновляются."
        )
        if self.notice:
            description = f"{self.notice}\n\n{description}"
        if selected is not None:
            role = f"<@&{selected.role_id}>" if selected.role_id else "Без роли"
            description += (
                f"\n\n**Выбранный источник: {selected.game}**\n"
                f"Источник: `{selected.provider}` · ID: `{selected.app_id}` · "
                f"Канал: <#{selected.channel_id}> · Роль: {role}\n"
                f"Состояние: {'🟢 Включён' if selected.enabled else '⚫ Отключён'}"
            )
        elif not sources:
            description += "\n\nИсточников пока нет. Нажмите «Добавить игру»."

        embed = create_embed("Game News • Источники", description, guild, bot=self.cog.bot)
        for source in page_sources:
            if source.id is None:
                continue
            channel = guild.get_channel(source.channel_id) if guild else None
            destination = channel.mention if channel else f"<#{source.channel_id}>"
            role = f"<@&{source.role_id}>" if source.role_id else "Без роли"
            marker = "🔘" if source.id == self.selected_id else "▫️"
            embed.add_field(
                name=f"{marker} #{source.id} · {source.game[:200]}",
                value=(
                    f"Источник: `{source.provider}` · ID: `{source.app_id}` · "
                    f"{'🟢 Включён' if source.enabled else '⚫ Отключён'}\n"
                    f"Канал: {destination} · Роль: {role}"
                ),
                inline=False,
            )
        embed.set_footer(text="Jersey • Systems")
        return embed

    async def _render(self, interaction: discord.Interaction) -> None:
        await self._refresh_components()
        await interaction.response.edit_message(embed=await self.make_embed(), view=self)

    async def _selected(self, interaction: discord.Interaction) -> None:
        if not await self.interaction_check(interaction):
            return
        value = self.selector.values[0] if self.selector.values else "__none__"
        self.selected_id = int(value) if value.isdigit() else None
        self.notice = None
        await self._render(interaction)

    @discord.ui.button(label="Вкл. / Выкл.", style=discord.ButtonStyle.primary, row=1)
    async def toggle(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self.interaction_check(interaction):
            return
        if self.selected_id is None:
            await interaction.response.send_message(
                embed=create_embed(
                    title="⚠️ Требуется действие",
                    description="Сначала выберите источник в списке.",
                    guild=interaction.guild,
                ),
                ephemeral=True,
            )
            return
        async with get_session() as session:
            source = await session.get(GameNewsSource, self.selected_id)
            if source is None or source.guild_id != self.guild_id:
                self.selected_id = None
                self.notice = "⚠️ Источник уже удалён. Список обновлён."
            else:
                source.enabled = not source.enabled
                status = "включён" if source.enabled else "отключён"
                name = source.game
                session.add(source)
                await session.commit()
                self.notice = f"✅ Источник **{name}** {status}."
        await self._render(interaction)

    @discord.ui.button(label="Удалить", style=discord.ButtonStyle.danger, row=1)
    async def remove(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self.interaction_check(interaction):
            return
        if self.selected_id is None:
            await interaction.response.send_message(
                embed=create_embed(
                    title="⚠️ Требуется действие",
                    description="Сначала выберите источник в списке.",
                    guild=interaction.guild,
                ),
                ephemeral=True,
            )
            return
        async with get_session() as session:
            source = await session.get(GameNewsSource, self.selected_id)
            if source is None or source.guild_id != self.guild_id:
                self.notice = "⚠️ Источник уже удалён. Список обновлён."
            else:
                name = source.game
                await session.delete(source)
                await session.commit()
                self.notice = f"🗑️ Источник **{name}** удалён."
        self.selected_id = None
        await self._render(interaction)

    @discord.ui.button(
        label="Изменить канал / роль",
        style=discord.ButtonStyle.secondary,
        row=2,
        emoji="⚙️",
    )
    async def edit_destination(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if not await self.interaction_check(interaction):
            return
        if self.selected_id is None:
            await interaction.response.send_message(
                embed=create_embed(
                    title="⚠️ Требуется действие",
                    description="Сначала выберите источник в списке.",
                    guild=interaction.guild,
                ),
                ephemeral=True,
            )
            return
        async with get_session() as session:
            source = await session.get(GameNewsSource, self.selected_id)
        if source is None or source.id is None or source.guild_id != self.guild_id:
            self.selected_id = None
            self.notice = "⚠️ Источник больше не существует. Список обновлён."
            await self._render(interaction)
            return
        await interaction.response.send_message(
            embed=create_embed(
                title="⚙️ Настройка назначения",
                description=(
                    f"Изменение назначения для **{source.game}**. Выберите новый канал "
                    "и роль. Если роль не выбрать, упоминание будет отключено."
                ),
                guild=interaction.guild,
            ),
            view=GameNewsEditDestinationView(self.cog, self.guild_id, source.id),
            ephemeral=True,
        )

    @discord.ui.button(label="Добавить игру", style=discord.ButtonStyle.success, row=2, emoji="➕")
    async def add_game(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if await self.interaction_check(interaction):
            await interaction.response.send_modal(GameNewsAddModal(self.cog, self.guild_id))

    @discord.ui.button(label="Назад", style=discord.ButtonStyle.secondary, row=3, emoji="↩️")
    async def back(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self.interaction_check(interaction):
            return
        view = GameNewsDashboardView(self.cog, self.guild_id, self.owner_id)
        await interaction.response.edit_message(embed=await view.make_embed(), view=view)

    @discord.ui.button(label="Предыдущая", style=discord.ButtonStyle.secondary, row=3, emoji="◀️")
    async def previous_page(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if not await self.interaction_check(interaction):
            return
        self.page = max(0, self.page - 1)
        self.selected_id = None
        self.notice = None
        await self._render(interaction)

    @discord.ui.button(label="Следующая", style=discord.ButtonStyle.secondary, row=3, emoji="▶️")
    async def next_page(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if not await self.interaction_check(interaction):
            return
        self.page += 1
        self.selected_id = None
        self.notice = None
        await self._render(interaction)


class GameNewsAddModal(discord.ui.Modal, title="Добавить источник Game News"):
    game = discord.ui.TextInput(
        label="Название игры (обязательно для Steam)",
        placeholder="Например: Dota 2 — для Fortnite можно оставить пустым",
        required=False,
        max_length=50,
    )
    provider = discord.ui.TextInput(
        label="Источник (для Fortnite можно не указывать)",
        placeholder="steam или epic — Fortnite определяется по названию",
        required=False,
        max_length=10,
    )
    app_id = discord.ui.TextInput(
        label="Steam AppID (только для Steam)",
        placeholder="Например: 570 — для Fortnite оставьте пустым",
        required=False,
        max_length=10,
    )

    def __init__(self, cog: GameNewsCog, guild_id: int) -> None:
        super().__init__(timeout=300)
        self.cog = cog
        self.guild_id = guild_id

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None or interaction.guild.id != self.guild_id:
            return
        try:
            game, provider, app_id = validate_game_news_source_input(
                str(self.game.value),
                str(self.provider.value),
                str(self.app_id.value),
            )
        except ValueError as error:
            await interaction.response.send_message(
                embed=create_embed(
                    title="⚠️ Проверьте данные источника",
                    description=str(error),
                    guild=interaction.guild,
                ),
                ephemeral=True,
            )
            return
        async with get_session() as session:
            existing = (
                await session.exec(
                    select(GameNewsSource).where(
                        GameNewsSource.guild_id == self.guild_id,
                        GameNewsSource.provider == provider,
                        GameNewsSource.app_id == app_id,
                    )
                )
            ).first()
        if existing:
            existing_game = "Fortnite" if existing.provider == "epic" else existing.game
            await interaction.response.send_message(
                embed=create_embed(
                    title="⚠️ Игра уже добавлена",
                    description=f"Этот источник уже добавлен как **{existing_game}**.",
                    guild=interaction.guild,
                ),
                ephemeral=True,
            )
            return
        await interaction.response.send_message(
            embed=create_embed(
                title="📢 Настройка публикаций",
                description="Выберите канал новостей и необязательную роль.",
                guild=interaction.guild,
            ),
            view=GameNewsDestinationView(self.cog, self.guild_id, game, app_id, provider=provider),
            ephemeral=True,
        )


class GameNewsDestinationView(GameNewsView):
    def __init__(
        self, cog: GameNewsCog, guild_id: int, game: str, app_id: int, *, provider: str = "steam"
    ) -> None:
        super().__init__(timeout=300)
        self.cog = cog
        self.guild_id = guild_id
        self.game = game
        self.app_id = app_id
        self.provider = provider
        self.selected_channel_id: int | None = None
        self.selected_role_id: int | None = None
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
        self.channel_select.callback = self._select_channel
        self.role_select.callback = self._select_role
        self.add_item(self.channel_select)
        self.add_item(self.role_select)

    async def _select_channel(self, interaction: discord.Interaction) -> None:
        self.selected_channel_id = _component_selected_id(interaction.data)
        log.debug(
            "Game News channel selected: guild_id=%s channel_id=%s",
            self.guild_id,
            self.selected_channel_id,
        )
        await interaction.response.defer()

    async def _select_role(self, interaction: discord.Interaction) -> None:
        self.selected_role_id = _component_selected_id(interaction.data)
        log.debug(
            "Game News role selected: guild_id=%s role_id=%s",
            self.guild_id,
            self.selected_role_id,
        )
        await interaction.response.defer()

    @discord.ui.button(label="Сохранить источник", style=discord.ButtonStyle.success, row=2)
    async def save(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if (
            interaction.guild is None
            or interaction.guild.id != self.guild_id
            or not is_guild_admin(interaction)
        ):
            await interaction.response.send_message(
                embed=create_embed(
                    title="⛔ Доступ запрещён",
                    description="Доступ запрещён.",
                    guild=interaction.guild,
                ),
                ephemeral=True,
            )
            return
        if self.selected_channel_id is None:
            await interaction.response.send_message(
                embed=create_embed(
                    title="⚠️ Требуется действие",
                    description="Сначала выберите канал новостей в списке выше.",
                    guild=interaction.guild,
                ),
                ephemeral=True,
            )
            return
        channel = interaction.guild.get_channel(self.selected_channel_id)
        if channel is None:
            try:
                channel = await interaction.guild.fetch_channel(self.selected_channel_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                channel = None
        if not isinstance(channel, discord.TextChannel):
            await interaction.response.send_message(
                embed=create_embed(
                    title="⚠️ Требуется действие",
                    description="Выбранный канал недоступен или не является текстовым каналом этого сервера. Выберите его заново.",
                    guild=interaction.guild,
                ),
                ephemeral=True,
            )
            return
        role = interaction.guild.get_role(self.selected_role_id) if self.selected_role_id else None
        if self.selected_role_id is not None and role is None:
            await interaction.response.send_message(
                embed=create_embed(
                    title="⚠️ Требуется действие",
                    description="Выбранная роль больше недоступна. Выберите её заново или оставьте поле пустым.",
                    guild=interaction.guild,
                ),
                ephemeral=True,
            )
            return
        async with get_session() as session:
            existing = (
                await session.exec(
                    select(GameNewsSource).where(
                        GameNewsSource.guild_id == self.guild_id,
                        GameNewsSource.provider == self.provider,
                        GameNewsSource.app_id == self.app_id,
                    )
                )
            ).first()
            if existing:
                existing_game = "Fortnite" if existing.provider == "epic" else existing.game
                await interaction.response.send_message(
                    embed=create_embed(
                        title="⚠️ Не удалось выполнить действие",
                        description=f"Этот источник уже добавлен как **{existing_game}**.",
                        guild=interaction.guild,
                    ),
                    ephemeral=True,
                )
                return
            source = GameNewsSource(
                guild_id=self.guild_id,
                game=self.game,
                provider=self.provider,
                app_id=self.app_id,
                channel_id=channel.id,
                role_id=role.id if role else None,
            )
            session.add(source)
            try:
                await session.commit()
                await session.refresh(source)
            except IntegrityError:
                await session.rollback()
                await interaction.response.send_message(
                    embed=create_embed(
                        title="⚠️ Игра уже добавлена",
                        description="Такой источник уже существует.",
                        guild=interaction.guild,
                    ),
                    ephemeral=True,
                )
                return

        view = await GameNewsSourcesView.create(
            self.cog,
            self.guild_id,
            interaction.user.id,
            selected_id=source.id,
        )
        await interaction.response.edit_message(embed=await view.make_embed(), view=view)


class GameNewsEditDestinationView(GameNewsView):
    def __init__(self, cog: GameNewsCog, guild_id: int, source_id: int) -> None:
        super().__init__(timeout=300)
        self.cog = cog
        self.guild_id = guild_id
        self.source_id = source_id
        self.selected_channel_id: int | None = None
        self.selected_role_id: int | None = None
        self.channel_select = discord.ui.ChannelSelect(
            channel_types=[discord.ChannelType.text],
            placeholder="Новый канал публикаций",
            min_values=1,
            max_values=1,
            row=0,
        )
        self.role_select = discord.ui.RoleSelect(
            placeholder="Новая роль (необязательно; пустой выбор отключает упоминание)",
            min_values=0,
            max_values=1,
            row=1,
        )
        self.channel_select.callback = self._select_channel
        self.role_select.callback = self._select_role
        self.add_item(self.channel_select)
        self.add_item(self.role_select)

    async def _select_channel(self, interaction: discord.Interaction) -> None:
        self.selected_channel_id = _component_selected_id(interaction.data)
        log.debug(
            "Game News channel selected: guild_id=%s channel_id=%s",
            self.guild_id,
            self.selected_channel_id,
        )
        await interaction.response.defer()

    async def _select_role(self, interaction: discord.Interaction) -> None:
        self.selected_role_id = _component_selected_id(interaction.data)
        log.debug(
            "Game News role selected: guild_id=%s role_id=%s",
            self.guild_id,
            self.selected_role_id,
        )
        await interaction.response.defer()

    @discord.ui.button(label="Сохранить", style=discord.ButtonStyle.success, row=2)
    async def save(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if (
            interaction.guild is None
            or interaction.guild.id != self.guild_id
            or not is_guild_admin(interaction)
        ):
            await interaction.response.send_message(
                embed=create_embed(
                    title="⛔ Доступ запрещён",
                    description="Доступ запрещён.",
                    guild=interaction.guild,
                ),
                ephemeral=True,
            )
            return
        if self.selected_channel_id is None:
            await interaction.response.send_message(
                embed=create_embed(
                    title="⚠️ Требуется действие",
                    description="Сначала выберите канал новостей в списке выше.",
                    guild=interaction.guild,
                ),
                ephemeral=True,
            )
            return
        channel = interaction.guild.get_channel(self.selected_channel_id)
        if channel is None:
            try:
                channel = await interaction.guild.fetch_channel(self.selected_channel_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                channel = None
        if not isinstance(channel, discord.TextChannel):
            await interaction.response.send_message(
                embed=create_embed(
                    title="⚠️ Требуется действие",
                    description="Выбранный канал недоступен или не является текстовым каналом этого сервера. Выберите его заново.",
                    guild=interaction.guild,
                ),
                ephemeral=True,
            )
            return
        role = interaction.guild.get_role(self.selected_role_id) if self.selected_role_id else None
        if self.selected_role_id is not None and role is None:
            await interaction.response.send_message(
                embed=create_embed(
                    title="⚠️ Требуется действие",
                    description="Выбранная роль больше недоступна. Выберите её заново или оставьте поле пустым.",
                    guild=interaction.guild,
                ),
                ephemeral=True,
            )
            return
        async with get_session() as session:
            source = await session.get(GameNewsSource, self.source_id)
            if source is None or source.guild_id != self.guild_id:
                await interaction.response.send_message(
                    embed=create_embed(
                        title="⚠️ Недоступно",
                        description="Источник больше не существует.",
                        guild=interaction.guild,
                    ),
                    ephemeral=True,
                )
                return
            source.channel_id = channel.id
            source.role_id = role.id if role else None
            session.add(source)
            await session.commit()

        view = await GameNewsSourcesView.create(
            self.cog,
            self.guild_id,
            interaction.user.id,
            selected_id=self.source_id,
        )
        await interaction.response.edit_message(embed=await view.make_embed(), view=view)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(GameNewsCog(bot))

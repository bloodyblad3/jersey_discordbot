from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, TypeGuard

import discord
from discord.ext import commands, tasks
from sqlalchemy import func, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import select

from jersey.config import settings
from jersey.database import get_session
from jersey.models import RedditDelivery, RedditFeed
from jersey.services.process import (
    ProcessExecutionError,
    build_child_process_environment,
    run_json_process,
)
from jersey.utils.embeds import create_reddit_embed
from jersey.utils.subreddit import normalize_subreddit

log = logging.getLogger(__name__)

JSONDict = dict[str, Any]


def _is_json_dict(value: object) -> TypeGuard[JSONDict]:
    return isinstance(value, dict) and all(isinstance(key, str) for key in value)


class RedditCog(commands.Cog):
    """Orchestrate the independent parser and publish its structured results."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._poll_lock = asyncio.Lock()
        self._last_force_at: float | None = None
        self._force_cooldown_seconds = 60.0

    async def cog_load(self) -> None:
        log.info(
            "[R01] Запуск планировщика Reddit (интервал: %d мин.)",
            settings.reddit_poll_interval_minutes,
        )
        self.check_feeds.change_interval(minutes=settings.reddit_poll_interval_minutes)
        self.check_feeds.start()
        self.maintenance.start()

    async def cog_unload(self) -> None:
        log.info("[R90] Остановка планировщика Reddit")
        self.check_feeds.cancel()
        self.maintenance.cancel()
        for task in (self.check_feeds.get_task(), self.maintenance.get_task()):
            if task is not None and task is not asyncio.current_task():
                try:
                    await task
                except asyncio.CancelledError:
                    log.info("[R91] Фоновая задача Reddit корректно остановлена")

    @tasks.loop(hours=24)
    async def maintenance(self) -> None:
        """Run bounded Reddit retention cleanup once per day."""
        try:
            parser_result = await self._run_parser("maintenance", {})
            cleanup = parser_result.get("cleanup", {})
            log.info(
                "Reddit state cleanup: sent_queue=%s, failed_queue=%s, monthly_usage=%s",
                cleanup.get("sent_queue", 0),
                cleanup.get("failed_queue", 0),
                cleanup.get("monthly_usage", 0),
            )
            async with get_session() as session:
                result = await session.execute(
                    text(
                        """
                        DELETE FROM reddit_deliveries
                        WHERE id IN (
                            SELECT id FROM (
                                SELECT id,
                                    ROW_NUMBER() OVER (
                                        PARTITION BY guild_id, lower(subreddit)
                                        ORDER BY delivered_at DESC, id DESC
                                    ) AS row_number
                                FROM reddit_deliveries
                            )
                            WHERE row_number > 500
                        )
                        RETURNING id
                        """
                    )
                )
                removed_count = len(result.fetchall())
                await session.commit()
                log.info("Reddit delivery ledger cleanup: removed=%d", removed_count)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Reddit database maintenance failed")

    @maintenance.before_loop
    async def before_maintenance(self) -> None:
        await self.bot.wait_until_ready()

    @tasks.loop(minutes=48)
    async def check_feeds(self) -> None:
        try:
            await self.poll_once()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception(
                "Необработанная ошибка цикла Reddit; следующая проверка останется запланирована"
            )

    @check_feeds.before_loop
    async def before_check_feeds(self) -> None:
        log.info("[R02] Ожидание готовности Discord перед проверкой Reddit")
        await self.bot.wait_until_ready()
        log.info("[R03] Discord готов; запускается проверка Reddit")

    @check_feeds.error
    async def check_feeds_error(self, error: BaseException) -> None:
        log.error("Reddit polling task stopped unexpectedly", exc_info=error)

    async def _run_parser(self, operation: str, payload: JSONDict) -> JSONDict:
        log.info("[R10] Запуск Reddit-парсера: операция %s", operation)
        result = await run_json_process(
            "jersey.parsers.reddit",
            operation,
            payload,
            timeout_seconds=float(settings.reddit_parser_timeout_seconds),
            env=build_child_process_environment(
                {
                    "REDDIT_STATE_DB": str(settings.reddit_state_db),
                    "REDLISTEN_KEY": settings.redlisten_key,
                    "LOG_LEVEL": settings.log_level,
                }
            ),
        )
        log.info("[R11] Reddit-парсер завершил операцию %s", operation)
        return result

    async def poll_once(self, *, force: bool = False) -> bool:
        """Run one parser cycle; force bypasses RSS validators and is rate-limited."""
        if self._poll_lock.locked():
            log.warning("Проверка Reddit пропущена: предыдущий цикл ещё выполняется")
            return False
        async with self._poll_lock:
            if force:
                now = time.monotonic()
                if (
                    self._last_force_at is not None
                    and now - self._last_force_at < self._force_cooldown_seconds
                ):
                    log.warning("Принудительная проверка Reddit отклонена: действует cooldown")
                    return False
                self._last_force_at = now

            log.info(
                "[R04] Начало %sцикла проверки Reddit",
                "принудительного " if force else "",
            )
            async with get_session() as session:
                feed_rows = (await session.exec(select(RedditFeed))).all()
                feeds: list[JSONDict] = [
                    {
                        "guild_id": row.guild_id,
                        "subreddit": row.subreddit,
                        "channel_id": row.channel_id,
                        "last_post_id": row.last_post_id,
                        "enabled": row.enabled,
                        "filter_categories_json": row.filter_categories_json,
                        "allowed_flairs_json": row.allowed_flairs_json,
                    }
                    for row in feed_rows
                    if row.enabled
                ]
            log.info("[R05] Загружено Reddit-лент из базы: %d", len(feeds))
            if not feeds:
                log.warning("Reddit: нет активных лент. Включите источник в /reddit.")
                return False
            if not settings.redlisten_key:
                log.error("Reddit отключён: REDLISTEN_KEY не настроен")
                return False

            try:
                result = await self._run_parser("fetch", {"feeds": feeds, "force": force})
            except (TimeoutError, ProcessExecutionError, OSError):
                log.exception("Не удалось выполнить отдельный Reddit-парсер")
                return False

            raw_posts = result.get("posts")
            if result.get("schema_version") != 1 or not isinstance(raw_posts, list):
                log.error("Reddit-парсер вернул неподдерживаемый JSON-контракт")
                return False
            log.info("[R12] Парсер вернул записей для публикации: %d", len(raw_posts))

            active_feeds: dict[str, JSONDict] = {
                f"{feed['guild_id']}:{str(feed['subreddit']).casefold()}": feed for feed in feeds
            }
            acknowledged: list[JSONDict] = []
            released: list[JSONDict] = []
            published = 0
            duplicates = 0
            for post in raw_posts:
                if not _is_json_dict(post):
                    log.warning("Пропущена некорректная запись Reddit")
                    continue
                claim = self._claim_reference(post)
                if claim is None:
                    log.warning("Пропущен Reddit-пост без идентификаторов доставки")
                    continue
                feed = active_feeds.get(str(post.get("feed_key", "")))
                if feed is None:
                    log.warning(
                        "Пост %s относится к неизвестной ленте; подтверждаем claim",
                        post.get("post_id"),
                    )
                    acknowledged.append(claim)
                    continue
                post["channel_id"] = feed["channel_id"]
                try:
                    if await self._was_delivered(post):
                        duplicates += 1
                        log.info("Пост %s уже опубликован; повтор пропущен", post["post_id"])
                        acknowledged.append(claim)
                        continue
                    await self._publish_post(post)
                    published += 1
                    acknowledged.append(claim)
                    await asyncio.sleep(1.5)
                except (discord.Forbidden, discord.NotFound, discord.HTTPException):
                    log.exception(
                        "Не удалось опубликовать Reddit-пост %s из r/%s",
                        post.get("post_id"),
                        post.get("subreddit"),
                    )
                    released.append(claim)
                except Exception:
                    log.exception(
                        "Неожиданная ошибка публикации Reddit-поста %s", post.get("post_id")
                    )
                    released.append(claim)

            log.info(
                "[R13] Итог цикла Reddit: получено=%d, опубликовано=%d, дубликатов=%d, "
                "освобождено для повтора=%d",
                len(raw_posts),
                published,
                duplicates,
                len(released),
            )
            await self._finish_claims("ack", acknowledged)
            await self._finish_claims("release", released)
            log.info("[R14] Цикл Reddit завершён")
            return True

    @staticmethod
    def _claim_reference(post: JSONDict) -> JSONDict | None:
        keys = ("feed_key", "post_id", "claim_token")
        if any(not post.get(key) for key in keys):
            return None
        return {key: post[key] for key in keys}

    async def _was_delivered(self, post: JSONDict) -> bool:
        async with get_session() as session:
            existing = (
                await session.exec(
                    select(RedditDelivery).where(
                        RedditDelivery.guild_id == int(post["guild_id"]),
                        func.lower(RedditDelivery.subreddit)
                        == normalize_subreddit(str(post["subreddit"])),
                        RedditDelivery.post_id == str(post["post_id"]),
                    )
                )
            ).first()
            return existing is not None

    async def _publish_post(self, post: JSONDict) -> None:
        channel_id = int(post["channel_id"])
        channel = self.bot.get_channel(channel_id)
        if channel is None:
            log.info("Канал %s отсутствует в кэше; запрашиваем Discord API", channel_id)
            channel = await self.bot.fetch_channel(channel_id)
        if not isinstance(channel, discord.abc.Messageable):
            raise TypeError(f"Configured Discord channel {channel_id} is not messageable")

        guild = self.bot.get_guild(int(post["guild_id"]))
        embed = create_reddit_embed(post, guild, self.bot)
        log.info(
            "Отправка r/%s: %s (канал %s)",
            post.get("subreddit"),
            post.get("title", post.get("post_id")),
            channel_id,
        )
        message = await channel.send(
            embed=embed,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        log.info("Опубликован Reddit-пост %s: %s", post.get("post_id"), message.jump_url)
        async with get_session() as session:
            session.add(
                RedditDelivery(
                    guild_id=int(post["guild_id"]),
                    subreddit=normalize_subreddit(str(post["subreddit"])),
                    post_id=str(post["post_id"]),
                    channel_id=channel_id,
                    message_id=message.id,
                )
            )
            try:
                await session.commit()
            except IntegrityError:
                await session.rollback()
                log.warning("Reddit-пост %s уже записан другой попыткой доставки", post["post_id"])

            feed = (
                await session.exec(
                    select(RedditFeed).where(
                        RedditFeed.guild_id == int(post["guild_id"]),
                        func.lower(RedditFeed.subreddit)
                        == normalize_subreddit(str(post["subreddit"])),
                    )
                )
            ).first()
            if feed is not None:
                feed.last_post_id = str(post["post_id"])
                session.add(feed)
                await session.commit()

    async def _finish_claims(self, operation: str, items: list[JSONDict]) -> None:
        if not items:
            return
        log.info("[R15] Передача %d claim в операцию %s", len(items), operation)
        try:
            result = await self._run_parser(operation, {"items": items})
            if not result.get("ok"):
                log.error("Reddit-парсер не подтвердил операцию %s", operation)
            else:
                log.info(
                    "Reddit-парсер подтвердил %d записей (%s)", result.get("updated", 0), operation
                )
        except (TimeoutError, ProcessExecutionError, OSError):
            log.exception(
                "Не удалось выполнить %s для Reddit claims; они станут доступны после lease",
                operation,
            )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(RedditCog(bot))

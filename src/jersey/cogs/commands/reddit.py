from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands
from sqlmodel import select

from jersey.config import settings
from jersey.database import get_session
from jersey.models import RedditFeed
from jersey.parsers.rss import FeedEntry
from jersey.permissions import can_manage_reddit
from jersey.parsers.reddit.client import MONTHLY_REQUEST_BUDGET
from jersey.parsers.reddit.flair import (
    default_disabled_flairs,
    default_flair_catalog,
    disabled_flairs_for_editor,
    extract_flair_tags,
    normalize_flair,
)
from jersey.parsers.reddit.relevance import classify_entry, priority_for_categories
from jersey.utils.embeds import create_embed, create_reddit_embed
from jersey.utils.subreddit import normalize_subreddit

log = logging.getLogger(__name__)

CATEGORY_LABELS: tuple[tuple[str, str], ...] = (
    ("OFFICIAL_NEWS", "Официальные новости"),
    ("ANNOUNCEMENT", "Анонсы"),
    ("UPDATE", "Обновления игры"),
    ("PATCH_NOTES", "Патчноуты и баланс"),
    ("LEAK", "Утечки"),
    ("DATAMINE", "Датамайны"),
    ("GAME_DISCOVERY", "Игровые открытия"),
    ("UPCOMING_CONTENT", "Будущий контент"),
    ("BUG_FIXES", "Ошибки и эксплойты"),
    ("KNOWN_ISSUES", "Известные проблемы"),
    ("HOTFIX", "Хотфиксы"),
    ("GAMEPLAY_FINDING", "Находки игрового процесса"),
    ("ESPORTS_NEWS", "Киберспорт"),
    ("ROSTER_CHANGE", "Изменения составов"),
    ("GUIDE", "Полезные гайды с новой информацией"),
)
CATEGORY_NAMES = {key: label for key, label in CATEGORY_LABELS}
RECOMMENDED_CATEGORIES = {key for key, _ in CATEGORY_LABELS}
NEWS_ONLY = {"OFFICIAL_NEWS", "ANNOUNCEMENT", "UPDATE", "PATCH_NOTES", "KNOWN_ISSUES", "HOTFIX"}
NEWS_AND_LEAKS = NEWS_ONLY | {"LEAK", "DATAMINE", "UPCOMING_CONTENT"}
PRESETS = {
    "recommended": RECOMMENDED_CATEGORIES,
    "news": NEWS_ONLY,
    "news_leaks": NEWS_AND_LEAKS,
    "important": RECOMMENDED_CATEGORIES,
}


def _parse_categories(value: str | None) -> set[str] | None:
    if not value or value == "null":
        return None
    try:
        parsed = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return None
    if not isinstance(parsed, list):
        return None
    return {item for item in parsed if isinstance(item, str) and item in CATEGORY_NAMES}


def _read_parser_snapshot(guild_id: int) -> dict[str, Any]:
    path = Path(settings.reddit_state_db)
    empty: dict[str, Any] = {
        "available": path.exists(),
        "last_attempt": None,
        "last_success": None,
        "last_error": None,
        "monthly_usage": 0,
        "queue": {},
        "stats": {"accepted": 0, "rejected": 0},
        "stats_by_period": {},
        "subreddit_stats": {},
        "published_by_subreddit": {},
        "category_stats": {},
        "recent": [],
        "flair_catalog": {},
    }
    if not path.exists():
        return empty
    try:
        with sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True) as connection:
            connection.row_factory = sqlite3.Row
            health = connection.execute(
                "SELECT last_attempt_at, last_success_at, last_error "
                "FROM reddit_fetch_status WHERE id = 1"
            ).fetchone()
            month = datetime.now(UTC).strftime("%Y-%m")
            usage = connection.execute(
                "SELECT request_count FROM reddit_monthly_usage WHERE month = ?",
                (month,),
            ).fetchone()
            empty["monthly_usage"] = int(usage["request_count"]) if usage else 0
            queue_rows = connection.execute(
                "SELECT status, COUNT(*) AS count FROM reddit_post_queue "
                "WHERE feed_key LIKE ? GROUP BY status",
                (f"{guild_id}:%",),
            ).fetchall()
            stats_by_period: dict[str, dict[str, int]] = {}
            subreddit_stats: dict[str, dict[str, int]] = {}
            published_by_subreddit: dict[str, int] = {}
            category_stats: dict[str, int] = {}
            flair_catalog: dict[str, set[str]] = {}
            recent_rows: list[sqlite3.Row] = []
            try:
                for days in (1, 7, 30):
                    since = (datetime.now(UTC) - timedelta(days=days)).isoformat()
                    stats_rows = connection.execute(
                        "SELECT decision, COUNT(*) AS count FROM reddit_classification_log "
                        "WHERE feed_key LIKE ? AND created_at >= ? GROUP BY decision",
                        (f"{guild_id}:%", since),
                    ).fetchall()
                    counts = {str(row["decision"]): int(row["count"]) for row in stats_rows}
                    published = connection.execute(
                        "SELECT COUNT(*) AS count FROM reddit_post_queue "
                        "WHERE feed_key LIKE ? AND status = 'sent' AND delivered_at >= ?",
                        (f"{guild_id}:%", since),
                    ).fetchone()
                    accepted = counts.get("ACCEPT", 0)
                    rejected = counts.get("REJECT", 0)
                    stats_by_period[str(days)] = {
                        "found": accepted + rejected,
                        "accepted": accepted,
                        "rejected": rejected,
                        "published": int(published["count"]) if published else 0,
                    }

                since_30d = (datetime.now(UTC) - timedelta(days=30)).isoformat()
                subreddit_rows = connection.execute(
                    "SELECT subreddit, decision, COUNT(*) AS count "
                    "FROM reddit_classification_log "
                    "WHERE feed_key LIKE ? AND created_at >= ? "
                    "GROUP BY subreddit, decision ORDER BY subreddit",
                    (f"{guild_id}:%", since_30d),
                ).fetchall()
                for row in subreddit_rows:
                    subreddit_stats.setdefault(str(row["subreddit"]), {})[
                        str(row["decision"]).lower()
                    ] = int(row["count"])

                published_rows = connection.execute(
                    "SELECT feed_key, COUNT(*) AS count FROM reddit_post_queue "
                    "WHERE feed_key LIKE ? AND status = 'sent' AND delivered_at >= ? "
                    "GROUP BY feed_key",
                    (f"{guild_id}:%", since_30d),
                ).fetchall()
                for row in published_rows:
                    subreddit = str(row["feed_key"]).split(":", 1)[-1]
                    published_by_subreddit[subreddit] = int(row["count"])

                category_rows = connection.execute(
                    "SELECT categories_json FROM reddit_classification_log "
                    "WHERE feed_key LIKE ? AND created_at >= ?",
                    (f"{guild_id}:%", since_30d),
                ).fetchall()
                for row in category_rows:
                    for category in json.loads(row["categories_json"]):
                        name = str(category)
                        category_stats[name] = category_stats.get(name, 0) + 1

                flair_rows = connection.execute(
                    "SELECT subreddit, rss_tags_json FROM reddit_classification_log "
                    "WHERE feed_key LIKE ? AND created_at >= ?",
                    (f"{guild_id}:%", since_30d),
                ).fetchall()
                for row in flair_rows:
                    subreddit = str(row["subreddit"]).casefold()
                    raw_tags = json.loads(row["rss_tags_json"])
                    if isinstance(raw_tags, list):
                        flair_catalog.setdefault(subreddit, set()).update(
                            extract_flair_tags(
                                (str(tag) for tag in raw_tags),
                                str(row["subreddit"]),
                            )
                        )

                recent_rows = connection.execute(
                    "SELECT subreddit, title, decision, reason, categories_json, updated_at "
                    "FROM reddit_classification_log WHERE feed_key LIKE ? "
                    "ORDER BY updated_at DESC LIMIT 12",
                    (f"{guild_id}:%",),
                ).fetchall()
            except sqlite3.OperationalError:
                # Older parser state databases are upgraded by RedditStateStore
                # when the parser next starts; the control panel remains usable.
                pass

        if health:
            empty["last_attempt"] = health["last_attempt_at"]
            empty["last_success"] = health["last_success_at"]
            empty["last_error"] = health["last_error"]
        empty["queue"] = {str(row["status"]): int(row["count"]) for row in queue_rows}
        empty["stats_by_period"] = stats_by_period
        empty["stats"] = {
            "accepted": stats_by_period.get("7", {}).get("accepted", 0),
            "rejected": stats_by_period.get("7", {}).get("rejected", 0),
        }
        empty["subreddit_stats"] = subreddit_stats
        empty["published_by_subreddit"] = published_by_subreddit
        empty["category_stats"] = category_stats
        all_subreddits = set(flair_catalog) | {
            "dota2",
            "deadlockthegame",
            "wutheringwaves",
            "wutheringwavesleaks",
        }
        empty["flair_catalog"] = {
            subreddit: list(
                dict.fromkeys(
                    [
                        *default_flair_catalog(subreddit),
                        *sorted(flair_catalog.get(subreddit, set()), key=str.casefold),
                    ]
                )
            )
            for subreddit in all_subreddits
        }
        empty["recent"] = [
            {
                "subreddit": row["subreddit"],
                "title": row["title"],
                "decision": row["decision"],
                "reason": row["reason"],
                "categories": json.loads(row["categories_json"]),
                "updated_at": row["updated_at"],
            }
            for row in recent_rows
        ]
    except sqlite3.Error:
        log.exception("Could not read Reddit parser diagnostics")
        empty["error"] = "Не удалось прочитать локальную SQLite-базу парсера."
    return empty


async def _get_feeds(guild_id: int) -> list[RedditFeed]:
    async with get_session() as session:
        return list(
            (
                await session.exec(
                    select(RedditFeed)
                    .where(RedditFeed.guild_id == guild_id)
                    .order_by(RedditFeed.subreddit)
                )
            ).all()
        )


def _localize_classification_reason(reason: str) -> str:
    fixed_reasons = {
        "question without concrete news evidence": "вопрос без конкретных признаков новости",
        "speculation/discussion without concrete evidence": (
            "спекуляция или обсуждение без подтверждённых сведений"
        ),
        "no concrete game-news signals": "нет конкретных признаков игровой новости",
        "insufficient game-news context": "недостаточно игрового контекста",
        "filtered by this subreddit category policy": (
            "отфильтровано настройками категорий сообщества"
        ),
        "official author with factual update": "официальный автор и фактическое обновление",
    }
    if reason in fixed_reasons:
        return fixed_reasons[reason]
    if reason.startswith("flair disabled by this subreddit policy: "):
        flair = reason.partition(": ")[2]
        return f"flair отключён настройками сообщества: {flair}"
    if reason.startswith("content type: "):
        labels = {
            "meme": "мем",
            "fan_art": "фан-арт",
            "gameplay_media": "игровой клип или скриншот",
            "guide": "руководство",
            "personal_opinion": "личное мнение или обзор",
            "poll": "опрос",
        }
        values = reason.partition(": ")[2].split(", ")
        return "Тип публикации: " + ", ".join(labels.get(value, value) for value in values)

    localized_parts: list[str] = []
    for part in reason.split(", "):
        if part.startswith("title:"):
            category = part.partition(":")[2]
            localized_parts.append(f"Заголовок: {CATEGORY_NAMES.get(category, category)}")
        elif part.startswith("summary:"):
            category = part.partition(":")[2]
            localized_parts.append(f"Текст публикации: {CATEGORY_NAMES.get(category, category)}")
        elif part.startswith("subreddit-context:"):
            category = part.partition(":")[2]
            localized_parts.append(f"Контекст сообщества: {CATEGORY_NAMES.get(category, category)}")
        else:
            localized_parts.append(part)
    return " • ".join(localized_parts)


def _dashboard_embed(
    section: str,
    guild: discord.Guild,
    bot: commands.Bot,
    feeds: list[RedditFeed],
    snapshot: dict[str, Any],
) -> discord.Embed:
    titles = {
        "overview": "ЦЕНТР УПРАВЛЕНИЯ REDDIT",
        "sources": "REDDIT • ИСТОЧНИКИ",
        "filters": "REDDIT • ФИЛЬТРЫ",
        "statistics": "REDDIT • СТАТИСТИКА",
        "flair": "REDDIT • FLAIR",
        "logs": "REDDIT • ПОСЛЕДНИЕ РЕШЕНИЯ",
        "diagnostics": "REDDIT • ДИАГНОСТИКА",
    }
    embed = create_embed(
        title=titles.get(section, "ЦЕНТР УПРАВЛЕНИЯ REDDIT"),
        guild=guild,
        bot=bot,
    )
    active = sum(feed.enabled for feed in feeds)
    if section == "overview":
        queue = snapshot.get("queue", {})
        stats = snapshot.get("stats", {})
        embed.description = (
            "Мониторинг RSS и состояние публикаций. Панель читает только локальные данные; "
            "при открытии запросы к Reddit или провайдеру RSS не отправляются."
        )
        embed.add_field(
            name="Проверка RSS",
            value=f"• Интервал: `{settings.reddit_poll_interval_minutes} мин`\n"
            f"• Последняя попытка: `{snapshot.get('last_attempt') or '—'}`\n"
            f"• Последний успех: `{snapshot.get('last_success') or '—'}`",
            inline=False,
        )
        embed.add_field(
            name="Источники",
            value=f"`{active}` активно / `{len(feeds)}` настроено",
            inline=True,
        )
        embed.add_field(
            name="Решения • 7 дней",
            value=f"ПРИНЯТО `{stats.get('accepted', 0)}`\nОТКЛОНЕНО `{stats.get('rejected', 0)}`",
            inline=True,
        )
        embed.add_field(
            name="Очередь публикаций",
            value=(
                f"Ожидают `{queue.get('pending', 0)}` • "
                f"Зарезервировано `{queue.get('leased', 0)}`\n"
                f"Отправлено `{queue.get('sent', 0)}` • Ошибки `{queue.get('failed', 0)}`"
            ),
            inline=False,
        )
        embed.add_field(
            name="База парсера",
            value="Доступна" if snapshot.get("available") else "Ещё не создана",
            inline=True,
        )
        embed.add_field(
            name="Ключ Redlisten",
            value="Настроен" if settings.redlisten_key else "Не задан",
            inline=True,
        )
        monthly_usage = int(snapshot.get("monthly_usage", 0))
        embed.add_field(
            name="Запросы Redlisten за месяц",
            value=(
                f"`{monthly_usage}/{MONTHLY_REQUEST_BUDGET}` • осталось "
                f"`{max(0, MONTHLY_REQUEST_BUDGET - monthly_usage)}`"
            ),
            inline=True,
        )
        if snapshot.get("last_error"):
            embed.add_field(
                name="Последняя ошибка RSS", value=str(snapshot["last_error"])[:900], inline=False
            )
    elif section == "sources":
        embed.description = "Управление игровыми сообществами и каналами для публикаций."
        if not feeds:
            embed.description += (
                "\n\nИсточники ещё не добавлены. Используйте кнопку **Добавить источник** ниже."
            )
        subreddit_stats = snapshot.get("subreddit_stats", {})
        published_stats = snapshot.get("published_by_subreddit", {})
        for feed in feeds[:20]:
            channel = guild.get_channel(feed.channel_id)
            state = "🟢 Включён" if feed.enabled else "⚫ Отключён"
            destination = channel.mention if channel else "⚠️ Канал недоступен"
            counts = subreddit_stats.get(feed.subreddit.lower(), {})
            accepted = counts.get("accept", 0)
            rejected = counts.get("reject", 0)
            published = published_stats.get(feed.subreddit.lower(), 0)
            embed.add_field(
                name=f"r/{feed.subreddit} • {state}",
                value=(
                    f"Канал: {destination}\n"
                    f"За 30 дней: найдено `{accepted + rejected}` • "
                    f"принято `{accepted}` • отклонено `{rejected}` • "
                    f"опубликовано `{published}`"
                ),
                inline=True,
            )
        if len(feeds) > 20:
            embed.set_footer(text=f"Показано 20 из {len(feeds)} источников")
    elif section == "filters":
        embed.description = (
            "Настройки категорий независимы для каждого subreddit. Сначала публикация "
            "должна пройти "
            "проверку классификатора; затем выбранные категории определяют, попадёт ли "
            "она в очередь.\n\n"
            "**Профили:** Рекомендуемые, Только новости, Новости + утечки, Всё важное.\n"
            "Критические хотфиксы и официально подтверждённые инциденты остаются видимыми."
        )
        for feed in feeds[:20]:
            categories = _parse_categories(feed.filter_categories_json)
            label = (
                "Все категории"
                if categories is None
                else (
                    ", ".join(CATEGORY_NAMES[item] for item in sorted(categories))
                    or "Категории не выбраны"
                )
            )
            embed.add_field(
                name=f"r/{feed.subreddit}",
                value=f"{'Включён' if feed.enabled else 'Отключён'} • {label[:700]}",
                inline=False,
            )
    elif section == "statistics":
        periods = snapshot.get("stats_by_period", {})
        for days, label in ((1, "24 часа"), (7, "7 дней"), (30, "30 дней")):
            values = periods.get(str(days), {})
            embed.add_field(
                name=label,
                value=(
                    f"Найдено `{values.get('found', 0)}` • "
                    f"Принято `{values.get('accepted', 0)}`\n"
                    f"Отклонено `{values.get('rejected', 0)}` • "
                    f"Опубликовано `{values.get('published', 0)}`"
                ),
                inline=True,
            )
        subreddit_stats = snapshot.get("subreddit_stats", {})
        if subreddit_stats:
            distribution = [
                f"**r/{name}** — ПРИНЯТО `{values.get('accept', 0)}`, "
                f"ОТКЛОНЕНО `{values.get('reject', 0)}`"
                for name, values in sorted(subreddit_stats.items())
            ]
            embed.add_field(
                name="По subreddit • 30 дней",
                value="\n".join(distribution)[:1024],
                inline=False,
            )
        category_stats = snapshot.get("category_stats", {})
        if category_stats:
            distribution = sorted(category_stats.items(), key=lambda item: item[1], reverse=True)[
                :10
            ]
            embed.add_field(
                name="По категориям • 30 дней",
                value="\n".join(
                    f"{CATEGORY_NAMES.get(name, name)}: `{count}`" for name, count in distribution
                )[:1024],
                inline=False,
            )
    elif section == "flair":
        embed.description = (
            "Настройки применяются отдельно к каждому subreddit. "
            "Отключённый тег блокирует публикацию. Неизвестные и отсутствующие теги "
            "сами по себе не одобряют пост: его может пропустить семантический фильтр. "
            "Показаны известные теги сообщества и новые значения, обнаруженные в RSS."
        )
        catalog = snapshot.get("flair_catalog", {})
        for feed in feeds[:20]:
            tags = list(
                dict.fromkeys(
                    [
                        *default_flair_catalog(feed.subreddit),
                        *catalog.get(feed.subreddit.casefold(), []),
                    ]
                )
            )
            disabled = disabled_flairs_for_editor(feed.allowed_flairs_json, tags, feed.subreddit)
            enabled_count = sum(1 for tag in tags if normalize_flair(tag) not in disabled)
            if not tags:
                value = (
                    "Пока нет обнаруженных тегов. После получения публикаций "
                    "с RSS они появятся здесь."
                )
            else:
                states = [
                    f"{'🔴' if normalize_flair(tag) in disabled else '🟢'} {tag}"
                    for tag in tags[:12]
                ]
                value = (
                    f"Включено {enabled_count}/{len(tags)}\n"
                    + "\n".join(states)
                    + (f"\n…и ещё {len(tags) - 12}" if len(tags) > 12 else "")
                )
            embed.add_field(name=f"r/{feed.subreddit}", value=value[:1024], inline=False)
        if not feeds:
            embed.description += "\n\nСначала добавьте хотя бы один subreddit."
    elif section == "logs":
        recent = snapshot.get("recent", [])
        if not recent:
            embed.description = (
                "История классификации пока пуста. После следующего запуска парсер "
                "начнёт сохранять "
                "решения о принятии и отклонении публикаций."
            )
        else:
            for item in recent[:10]:
                decision = "🟢 ПРИНЯТО" if item["decision"] == "ACCEPT" else "🔴 ОТКЛОНЕНО"
                categories = (
                    ", ".join(CATEGORY_NAMES.get(name) or name for name in item["categories"])
                    or "ДРУГОЕ"
                )
                priority = priority_for_categories(item["categories"])
                reason = _localize_classification_reason(item["reason"])
                value = f"{decision} • {priority} • {categories}\n{reason[:180]}"
                embed.add_field(
                    name=f"r/{item['subreddit']} • {item['title'][:180]}",
                    value=value[:1000],
                    inline=False,
                )
    elif section == "diagnostics":
        queue = snapshot.get("queue", {})
        embed.description = (
            f"База парсера: {'доступна' if snapshot.get('available') else 'не создана'}\n"
            f"Ключ Redlisten: {'настроен' if settings.redlisten_key else 'не задан'}\n"
            f"Интервал проверки: {settings.reddit_poll_interval_minutes} мин\n"
            f"Активные источники: {active}/{len(feeds)}"
        )
        embed.add_field(
            name="Очередь",
            value=(
                "\n".join(f"{key}: `{value}`" for key, value in sorted(queue.items()))
                or "Очередь пуста"
            ),
            inline=True,
        )
        embed.add_field(
            name="Последняя успешная проверка",
            value=str(snapshot.get("last_success") or "Успешных проверок пока нет"),
            inline=True,
        )
        if snapshot.get("last_error"):
            embed.add_field(
                name="Последняя ошибка", value=str(snapshot["last_error"])[:1000], inline=False
            )
        if snapshot.get("error"):
            embed.add_field(
                name="Предупреждение базы данных",
                value=str(snapshot["error"]),
                inline=False,
            )
    return embed


async def _return_to_dashboard(
    interaction: discord.Interaction,
    bot: commands.Bot,
    guild_id: int,
    owner_id: int,
    section: str,
) -> None:
    guild = interaction.guild
    if guild is None or guild.id != guild_id:
        await interaction.response.send_message(
            embed=create_embed(
                title="⚠️ Не удалось выполнить действие",
                description="Эта панель доступна только на сервере.",
                guild=interaction.guild,
            ),
            ephemeral=True,
        )
        return
    feeds = await _get_feeds(guild_id)
    snapshot = await asyncio.to_thread(_read_parser_snapshot, guild_id)
    view = RedditDashboardView(bot, guild_id, owner_id, section)
    await interaction.response.edit_message(
        embed=_dashboard_embed(section, guild, bot, feeds, snapshot),
        view=view,
    )


class RedditDashboardView(discord.ui.View):
    def __init__(self, bot: commands.Bot, guild_id: int, owner_id: int, section: str = "overview"):
        super().__init__(timeout=600)
        self.bot = bot
        self.guild_id = guild_id
        self.owner_id = owner_id
        self.section = section

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.guild_id != self.guild_id or not can_manage_reddit(interaction):
            await interaction.response.send_message(
                embed=create_embed(
                    title="⛔ Доступ запрещён",
                    description="У вас нет прав на управление Reddit этой гильдии.",
                    guild=interaction.guild,
                ),
                ephemeral=True,
            )
            return False
        return True

    async def render(self, interaction: discord.Interaction, section: str | None = None) -> None:
        self.section = section or self.section
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                embed=create_embed(
                    title="⚠️ Не удалось выполнить действие",
                    description="Эта панель доступна только на сервере.",
                    guild=interaction.guild,
                ),
                ephemeral=True,
            )
            return
        feeds = await _get_feeds(self.guild_id)
        snapshot = await asyncio.to_thread(_read_parser_snapshot, self.guild_id)
        embed = _dashboard_embed(self.section, guild, self.bot, feeds, snapshot)
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="Обзор", style=discord.ButtonStyle.primary, emoji="🏠", row=0)
    async def overview(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.render(interaction, "overview")

    @discord.ui.button(label="Источники", style=discord.ButtonStyle.secondary, emoji="📰", row=0)
    async def sources(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.render(interaction, "sources")

    @discord.ui.button(label="Фильтры", style=discord.ButtonStyle.secondary, emoji="🎛️", row=0)
    async def filters(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.render(interaction, "filters")

    @discord.ui.button(label="Статистика", style=discord.ButtonStyle.secondary, emoji="📊", row=0)
    async def statistics(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.render(interaction, "statistics")

    @discord.ui.button(label="Теги (flair)", style=discord.ButtonStyle.secondary, emoji="🏷️", row=1)
    async def flair(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.render(interaction, "flair")

    @discord.ui.button(label="Журнал", style=discord.ButtonStyle.secondary, emoji="📜", row=0)
    async def logs(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.render(interaction, "logs")

    @discord.ui.button(label="Диагностика", style=discord.ButtonStyle.secondary, emoji="🩺", row=1)
    async def diagnostics(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await self.render(interaction, "diagnostics")

    @discord.ui.button(
        label="Добавить источник", style=discord.ButtonStyle.success, emoji="➕", row=1
    )
    async def add_source(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(
            AddSourceModal(self.bot, self.guild_id, self.owner_id)
        )

    @discord.ui.button(label="Вкл. / выкл.", style=discord.ButtonStyle.secondary, emoji="🔄", row=1)
    async def toggle_source(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await _show_source_action(interaction, self.bot, self.guild_id, self.owner_id, "toggle")

    @discord.ui.button(
        label="Изменить канал", style=discord.ButtonStyle.secondary, emoji="📢", row=1
    )
    async def change_channel(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await _show_source_action(interaction, self.bot, self.guild_id, self.owner_id, "channel")

    @discord.ui.button(label="Удалить источник", style=discord.ButtonStyle.danger, emoji="🗑️", row=2)
    async def remove_source(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await _show_source_action(interaction, self.bot, self.guild_id, self.owner_id, "remove")

    @discord.ui.button(
        label="Настроить фильтры", style=discord.ButtonStyle.secondary, emoji="🎚️", row=2
    )
    async def edit_filters(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        feeds = await _get_feeds(self.guild_id)
        if not feeds:
            await interaction.response.send_message(
                embed=create_embed(
                    title="⚠️ Требуется действие",
                    description="Сначала добавьте subreddit.",
                    guild=interaction.guild,
                ),
                ephemeral=True,
            )
            return
        view = FilterSourceSelectView(self.bot, self.guild_id, self.owner_id, feeds)
        embed = create_embed(
            title="Выбор сообщества (subreddit)",
            description="Выберите сообщество, для которого нужно настроить фильтры.",
            guild=interaction.guild,
            bot=self.bot,
        )
        await interaction.response.edit_message(embed=embed, view=view)

    @discord.ui.button(
        label="Проверить классификацию", style=discord.ButtonStyle.secondary, emoji="🔎", row=2
    )
    async def test_classification(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await interaction.response.send_modal(TestClassificationModal(self.bot, interaction.guild))

    @discord.ui.button(
        label="Сбросить настройки", style=discord.ButtonStyle.danger, emoji="♻️", row=2
    )
    async def reset_configuration(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        view = ResetConfigurationView(self.bot, self.guild_id, self.owner_id)
        embed = create_embed(
            title="Подтверждение сброса Reddit",
            description=(
                "Будут восстановлены рекомендуемые фильтры категорий, очищены настройки "
                "flair и включены отключённые источники. "
                "Каналы публикаций, история доставки, данные дедупликации и очередь "
                "**не будут удалены**."
            ),
            guild=interaction.guild,
            bot=self.bot,
        )
        await interaction.response.edit_message(embed=embed, view=view)

    @discord.ui.button(
        label="Настроить flair", style=discord.ButtonStyle.secondary, emoji="🏷️", row=3
    )
    async def edit_flairs(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        feeds = await _get_feeds(self.guild_id)
        if not feeds:
            await interaction.response.send_message(
                embed=create_embed(
                    title="⚠️ Требуется действие",
                    description="Сначала добавьте subreddit.",
                    guild=interaction.guild,
                ),
                ephemeral=True,
            )
            return
        view = FlairSourceSelectView(self.bot, self.guild_id, self.owner_id, feeds)
        await interaction.response.edit_message(
            embed=create_embed(
                title="Выбор сообщества для настройки flair",
                description="Выберите subreddit. Теги обнаруживаются автоматически по RSS.",
                guild=interaction.guild,
                bot=self.bot,
            ),
            view=view,
        )

    @discord.ui.button(
        label="Проверить отправку", style=discord.ButtonStyle.secondary, emoji="📨", row=2
    )
    async def test_delivery(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await _show_source_action(interaction, self.bot, self.guild_id, self.owner_id, "test")

    @discord.ui.button(
        label="Force • следующий источник", style=discord.ButtonStyle.primary, emoji="⚡", row=3
    )
    async def force_poll(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        cog = self.bot.get_cog("RedditCog")
        poll = getattr(cog, "poll_once", None) if cog is not None else None
        if poll is None:
            embed = create_embed(
                title="REDDIT • ПАРСЕР НЕДОСТУПЕН",
                description=(
                    "Не удалось получить доступ к Reddit-парсеру. "
                    "Проверьте, загружен ли **RedditCog**, и повторите попытку."
                ),
                guild=interaction.guild,
                bot=self.bot,
            )
            embed.add_field(name="Статус", value="\u26a0\ufe0f Не запущено", inline=True)
            await interaction.followup.send(embed=embed, ephemeral=True)
            return
        try:
            started = await poll(force=True)
        except Exception:
            log.exception("Не удалось запустить принудительную проверку Reddit")
            started = False
        if started:
            embed = create_embed(
                title="REDDIT • ПРИНУДИТЕЛЬНАЯ ПРОВЕРКА",
                description=(
                    "\u2705 **Проверка завершена успешно.**\n"
                    "Принудительно проверен следующий источник по очереди."
                ),
                guild=interaction.guild,
                bot=self.bot,
            )
            embed.add_field(name="Расписание", value="Не изменено", inline=True)
            embed.add_field(name="Очередь публикаций", value="Сохранена", inline=True)
            embed.add_field(
                name="Режим",
                value="Force • следующий источник",
                inline=False,
            )
        else:
            embed = create_embed(
                title="REDDIT • ПРОВЕРКА НЕ ЗАПУЩЕНА",
                description=(
                    "\u26a0\ufe0f **Не удалось начать принудительную проверку.**\n"
                    "Возможно, другой цикл уже выполняется, нет активных источников "
                    "или действует защита от частых Force-запусков."
                ),
                guild=interaction.guild,
                bot=self.bot,
            )
            embed.add_field(name="Расписание", value="Не изменено", inline=True)
            embed.add_field(name="Очередь публикаций", value="Не затронута", inline=True)
        await interaction.followup.send(embed=embed, ephemeral=True)


class ResetConfigurationView(discord.ui.View):
    @discord.ui.button(label="Назад", style=discord.ButtonStyle.secondary, emoji="↩️", row=1)
    async def back(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await _return_to_dashboard(interaction, self.bot, self.guild_id, self.owner_id, "overview")

    def __init__(self, bot: commands.Bot, guild_id: int, owner_id: int):
        super().__init__(timeout=180)
        self.bot = bot
        self.guild_id = guild_id
        self.owner_id = owner_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.guild_id != self.guild_id or not can_manage_reddit(interaction):
            await interaction.response.send_message(
                embed=create_embed(
                    title="⛔ Доступ запрещён",
                    description="Доступ запрещён.",
                    guild=interaction.guild,
                ),
                ephemeral=True,
            )
            return False
        return True

    @discord.ui.button(
        label="Подтвердить сброс", style=discord.ButtonStyle.danger, emoji="⚠️", row=0
    )
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        async with get_session() as session:
            feeds = (
                await session.exec(select(RedditFeed).where(RedditFeed.guild_id == self.guild_id))
            ).all()
            for feed in feeds:
                feed.enabled = True
                feed.filter_categories_json = "null"
                feed.allowed_flairs_json = "[]"
                session.add(feed)
            await session.commit()
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                embed=create_embed(
                    title="⚠️ Не удалось выполнить действие",
                    description="Эта панель доступна только на сервере.",
                    guild=interaction.guild,
                ),
                ephemeral=True,
            )
            return
        dashboard = RedditDashboardView(self.bot, self.guild_id, self.owner_id, "overview")
        current_feeds = await _get_feeds(self.guild_id)
        snapshot = await asyncio.to_thread(_read_parser_snapshot, self.guild_id)
        await interaction.response.edit_message(
            embed=_dashboard_embed("overview", guild, self.bot, current_feeds, snapshot),
            view=dashboard,
        )

    @discord.ui.button(label="Отмена", style=discord.ButtonStyle.secondary, emoji="✖️", row=0)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                embed=create_embed(
                    title="⚠️ Не удалось выполнить действие",
                    description="Эта панель доступна только на сервере.",
                    guild=interaction.guild,
                ),
                ephemeral=True,
            )
            return
        dashboard = RedditDashboardView(self.bot, self.guild_id, self.owner_id, "overview")
        feeds = await _get_feeds(self.guild_id)
        snapshot = await asyncio.to_thread(_read_parser_snapshot, self.guild_id)
        await interaction.response.edit_message(
            embed=_dashboard_embed("overview", guild, self.bot, feeds, snapshot),
            view=dashboard,
        )


class AddSourceModal(discord.ui.Modal, title="Добавить источник Reddit"):
    subreddit = discord.ui.TextInput(
        label="Название сообщества (subreddit)",
        placeholder="WutheringWaves",
        min_length=2,
        max_length=64,
    )

    def __init__(self, bot: commands.Bot, guild_id: int, owner_id: int):
        super().__init__(timeout=300)
        self.bot = bot
        self.guild_id = guild_id
        self.owner_id = owner_id

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if interaction.guild_id != self.guild_id or not can_manage_reddit(interaction):
            await interaction.response.send_message(
                embed=create_embed(
                    title="⛔ Доступ запрещён",
                    description="Доступ запрещён.",
                    guild=interaction.guild,
                ),
                ephemeral=True,
            )
            return
        subreddit = normalize_subreddit(str(self.subreddit.value))
        if not subreddit:
            await interaction.response.send_message(
                embed=create_embed(
                    title="⚠️ Требуется действие",
                    description="Некорректное название subreddit.",
                    guild=interaction.guild,
                ),
                ephemeral=True,
            )
            return
        view = ChannelSelectView(
            self.bot, self.guild_id, self.owner_id, subreddit=subreddit, mode="add"
        )
        await interaction.response.send_message(
            embed=create_embed(
                title="➕ Добавление источника",
                description=f"Выберите канал для публикаций из r/{subreddit}.",
                guild=interaction.guild,
            ),
            view=view,
            ephemeral=True,
        )


class ChannelSelectView(discord.ui.View):
    @discord.ui.button(label="Назад", style=discord.ButtonStyle.secondary, emoji="↩️", row=1)
    async def back(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await _return_to_dashboard(interaction, self.bot, self.guild_id, self.owner_id, "sources")

    def __init__(
        self,
        bot: commands.Bot,
        guild_id: int,
        owner_id: int,
        *,
        subreddit: str,
        mode: str,
    ):
        super().__init__(timeout=180)
        self.bot = bot
        self.guild_id = guild_id
        self.owner_id = owner_id
        self.subreddit = subreddit
        self.mode = mode
        self.channel_select = discord.ui.ChannelSelect(
            placeholder="Выберите текстовый канал для публикаций",
            channel_types=[discord.ChannelType.text, discord.ChannelType.news],
            min_values=1,
            max_values=1,
        )
        self.channel_select.callback = self._selected
        self.add_item(self.channel_select)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.guild_id != self.guild_id or not can_manage_reddit(interaction):
            await interaction.response.send_message(
                embed=create_embed(
                    title="⛔ Доступ запрещён",
                    description="Доступ запрещён.",
                    guild=interaction.guild,
                ),
                ephemeral=True,
            )
            return False
        return True

    async def _selected(self, interaction: discord.Interaction) -> None:
        channel = self.channel_select.values[0]
        if interaction.guild is None or interaction.guild.id != self.guild_id:
            await interaction.response.send_message(
                embed=create_embed(
                    title="⚠️ Требуется действие",
                    description="Канал должен принадлежать этому серверу.",
                    guild=interaction.guild,
                ),
                ephemeral=True,
            )
            return
        target_channel = interaction.guild.get_channel(channel.id)
        bot_member = interaction.guild.me
        if not isinstance(target_channel, discord.TextChannel) or bot_member is None:
            await interaction.response.send_message(
                embed=create_embed(
                    title="⚠️ Не удалось выполнить действие",
                    description="Не удалось проверить выбранный текстовый канал.",
                    guild=interaction.guild,
                ),
                ephemeral=True,
            )
            return
        channel_permissions = target_channel.permissions_for(bot_member)
        if not channel_permissions.send_messages or not channel_permissions.embed_links:
            await interaction.response.send_message(
                embed=create_embed(
                    title="⚠️ Недостаточно прав",
                    description="У бота нет прав на отправку сообщений и встраивание ссылок в этом канале.",
                    guild=interaction.guild,
                ),
                ephemeral=True,
            )
            return
        async with get_session() as session:
            feed = (
                await session.exec(
                    select(RedditFeed).where(
                        RedditFeed.guild_id == self.guild_id,
                        RedditFeed.subreddit == self.subreddit,
                    )
                )
            ).first()
            if feed is None:
                feed = RedditFeed(
                    guild_id=self.guild_id,
                    subreddit=self.subreddit,
                    channel_id=channel.id,
                )
                session.add(feed)
            else:
                feed.channel_id = channel.id
                feed.enabled = True
                session.add(feed)
            await session.commit()
        embed = create_embed(
            title="Источник Reddit сохранён",
            description=f"r/{self.subreddit} → <#{channel.id}>",
            guild=interaction.guild,
            bot=self.bot,
        )
        dashboard = RedditDashboardView(self.bot, self.guild_id, self.owner_id, "sources")
        await interaction.response.edit_message(embed=embed, view=dashboard)


class SourceActionView(discord.ui.View):
    @discord.ui.button(label="Назад", style=discord.ButtonStyle.secondary, emoji="↩️", row=1)
    async def back(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await _return_to_dashboard(interaction, self.bot, self.guild_id, self.owner_id, "sources")

    def __init__(
        self,
        bot: commands.Bot,
        guild_id: int,
        owner_id: int,
        action: str,
        feeds: list[RedditFeed],
    ):
        super().__init__(timeout=180)
        self.bot = bot
        self.guild_id = guild_id
        self.owner_id = owner_id
        self.action = action
        options = [
            discord.SelectOption(
                label=f"r/{feed.subreddit}"[:100],
                value=str(feed.id),
                description=("Включён" if feed.enabled else "Отключён"),
            )
            for feed in feeds[:25]
        ]
        self.selector = discord.ui.Select(
            placeholder="Выберите сообщество (subreddit)",
            min_values=1,
            max_values=1,
            options=options,
        )
        self.selector.callback = self._selected
        self.add_item(self.selector)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.guild_id != self.guild_id or not can_manage_reddit(interaction):
            await interaction.response.send_message(
                embed=create_embed(
                    title="⛔ Доступ запрещён",
                    description="Доступ запрещён.",
                    guild=interaction.guild,
                ),
                ephemeral=True,
            )
            return False
        return True

    async def _selected(self, interaction: discord.Interaction) -> None:
        feed_id = int(self.selector.values[0])
        async with get_session() as session:
            feed = await session.get(RedditFeed, feed_id)
            if feed is None or feed.guild_id != self.guild_id:
                await interaction.response.send_message(
                    embed=create_embed(
                        title="⚠️ Недоступно",
                        description="Источник больше не существует.",
                        guild=interaction.guild,
                    ),
                    ephemeral=True,
                )
                return
            if self.action == "toggle":
                feed.enabled = not feed.enabled
                session.add(feed)
                result = f"r/{feed.subreddit}: {'включён' if feed.enabled else 'выключен'}"
                await session.commit()
            elif self.action == "channel":
                subreddit = feed.subreddit
                channel_view = ChannelSelectView(
                    self.bot,
                    self.guild_id,
                    self.owner_id,
                    subreddit=subreddit,
                    mode="channel",
                )
                await interaction.response.edit_message(
                    embed=create_embed(
                        title="Изменение канала публикаций",
                        description=f"Выберите новый канал для r/{subreddit}.",
                        guild=interaction.guild,
                        bot=self.bot,
                    ),
                    view=channel_view,
                )
                return
            elif self.action == "test":
                subreddit = feed.subreddit
                channel_id = feed.channel_id
            else:
                result = f"Источник r/{feed.subreddit} удалён"
                await session.delete(feed)
                await session.commit()
        if self.action == "test":
            guild = interaction.guild
            if guild is None:
                await interaction.response.send_message(
                    embed=create_embed(
                        title="⚠️ Не удалось выполнить действие",
                        description="Эта панель доступна только на сервере.",
                        guild=interaction.guild,
                    ),
                    ephemeral=True,
                )
                return
            dashboard = RedditDashboardView(self.bot, self.guild_id, self.owner_id, "sources")
            channel = self.bot.get_channel(channel_id)
            if channel is None:
                try:
                    channel = await self.bot.fetch_channel(channel_id)
                except (discord.Forbidden, discord.NotFound, discord.HTTPException):
                    channel = None
            if not isinstance(channel, discord.abc.Messageable):
                await interaction.response.edit_message(
                    embed=create_embed(
                        title="Не удалось отправить тест",
                        description=(
                            "Указанный канал недоступен или не поддерживает отправку сообщений."
                        ),
                        guild=guild,
                        bot=self.bot,
                    ),
                    view=dashboard,
                )
                return
            await interaction.response.defer()
            test_embed = create_reddit_embed(
                {
                    "title": "Тестовая публикация Jersey Reddit",
                    "summary": (
                        "Это тестовое сообщение. Оно не изменяет RSS-курсор, "
                        "очередь парсера или историю публикаций Reddit."
                    ),
                    "url": "https://www.reddit.com/",
                    "author": "Jersey",
                    "subreddit": subreddit,
                    "post_id": "test-preview",
                    "priority": "P7",
                },
                guild,
                self.bot,
            )
            try:
                await channel.send(
                    embed=test_embed,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                description = (
                    f"Тестовое сообщение отправлено в <#{channel_id}>. "
                    "Очередь парсера и история публикаций не изменены."
                )
            except (discord.Forbidden, discord.NotFound, discord.HTTPException) as error:
                description = f"Discord отклонил тестовое сообщение: {type(error).__name__}"
            await interaction.edit_original_response(
                embed=create_embed(
                    title="Тестовая публикация Reddit",
                    description=description,
                    guild=guild,
                    bot=self.bot,
                ),
                view=dashboard,
            )
            return
        dashboard = RedditDashboardView(self.bot, self.guild_id, self.owner_id, "sources")
        await interaction.response.edit_message(
            embed=create_embed(
                title="Источник Reddit обновлён",
                description=result,
                guild=interaction.guild,
                bot=self.bot,
            ),
            view=dashboard,
        )


async def _show_source_action(
    interaction: discord.Interaction,
    bot: commands.Bot,
    guild_id: int,
    owner_id: int,
    action: str,
) -> None:
    feeds = await _get_feeds(guild_id)
    if not feeds:
        await interaction.response.send_message(
            embed=create_embed(
                title="⚠️ Недоступно", description="Источники не настроены.", guild=interaction.guild
            ),
            ephemeral=True,
        )
        return
    view = SourceActionView(bot, guild_id, owner_id, action, feeds)
    await interaction.response.edit_message(
        embed=create_embed(
            title="Выбор источника",
            description="Выберите subreddit, для которого нужно выполнить действие.",
            guild=interaction.guild,
            bot=bot,
        ),
        view=view,
    )


class FilterSourceSelectView(discord.ui.View):
    @discord.ui.button(label="Назад", style=discord.ButtonStyle.secondary, emoji="↩️", row=1)
    async def back(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await _return_to_dashboard(interaction, self.bot, self.guild_id, self.owner_id, "filters")

    def __init__(
        self,
        bot: commands.Bot,
        guild_id: int,
        owner_id: int,
        feeds: list[RedditFeed],
    ):
        super().__init__(timeout=180)
        self.bot = bot
        self.guild_id = guild_id
        self.owner_id = owner_id
        options = [
            discord.SelectOption(
                label=f"r/{feed.subreddit}"[:100],
                value=str(feed.id),
                description=("Включён" if feed.enabled else "Отключён"),
            )
            for feed in feeds[:25]
        ]
        self.selector = discord.ui.Select(
            placeholder="Выберите subreddit для настройки",
            min_values=1,
            max_values=1,
            options=options,
        )
        self.selector.callback = self._selected
        self.add_item(self.selector)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.guild_id != self.guild_id or not can_manage_reddit(interaction):
            await interaction.response.send_message(
                embed=create_embed(
                    title="⛔ Доступ запрещён",
                    description="Доступ запрещён.",
                    guild=interaction.guild,
                ),
                ephemeral=True,
            )
            return False
        return True

    async def _selected(self, interaction: discord.Interaction) -> None:
        feed_id = int(self.selector.values[0])
        async with get_session() as session:
            feed = await session.get(RedditFeed, feed_id)
            if feed is None or feed.guild_id != self.guild_id:
                await interaction.response.send_message(
                    embed=create_embed(
                        title="⚠️ Недоступно",
                        description="Источник больше не существует.",
                        guild=interaction.guild,
                    ),
                    ephemeral=True,
                )
                return
        editor = FilterEditorView(self.bot, self.guild_id, self.owner_id, feed)
        await interaction.response.edit_message(embed=editor.make_embed(), view=editor)


class FilterEditorView(discord.ui.View):
    def __init__(
        self,
        bot: commands.Bot,
        guild_id: int,
        owner_id: int,
        feed: RedditFeed,
        pending: set[str] | None = None,
    ):
        super().__init__(timeout=600)
        self.bot = bot
        self.guild_id = guild_id
        self.owner_id = owner_id
        if feed.id is None:
            raise ValueError("Reddit source must be persisted before editing filters")
        self.feed_id = feed.id
        self.subreddit = feed.subreddit
        if pending is None:
            настроено = _parse_categories(feed.filter_categories_json)
            self.pending = set(RECOMMENDED_CATEGORIES) if настроено is None else настроено
        else:
            self.pending = set(pending)
        self._build_items()

    def _build_items(self) -> None:
        self.clear_items()
        back = discord.ui.Button(
            label="Назад", style=discord.ButtonStyle.secondary, emoji="↩️", row=3
        )
        back.callback = self._back
        self.add_item(back)
        options = [
            discord.SelectOption(
                label=label,
                value=key,
                default=key in (self.pending or set()),
            )
            for key, label in CATEGORY_LABELS
        ]
        self.category_select = discord.ui.Select(
            placeholder="Выберите разрешённые категории публикаций",
            min_values=0,
            max_values=len(CATEGORY_LABELS),
            options=options,
            row=0,
        )
        self.category_select.callback = self._categories_changed
        self.add_item(self.category_select)

        for label, preset, row in (
            ("Рекомендуемые", "recommended", 1),
            ("Только новости", "news", 1),
            ("Новости + утечки", "news_leaks", 1),
            ("Всё важное", "important", 2),
        ):
            button = discord.ui.Button(
                label=label,
                style=discord.ButtonStyle.secondary,
                emoji={"recommended": "⭐", "news": "📰", "news_leaks": "🕵️", "important": "📢"}[
                    preset
                ],
                row=row,
            )

            async def callback(interaction: discord.Interaction, p: str = preset) -> None:
                if not await self.interaction_check(interaction):
                    return
                updated = set(PRESETS[p])
                view = FilterEditorView(
                    self.bot,
                    self.guild_id,
                    self.owner_id,
                    await self._get_feed(),
                    pending=updated,
                )
                await interaction.response.edit_message(embed=view.make_embed(), view=view)

            button.callback = callback
            self.add_item(button)

        save = discord.ui.Button(
            label="Сохранить", style=discord.ButtonStyle.success, emoji="💾", row=2
        )
        save.callback = self._save
        self.add_item(save)
        cancel = discord.ui.Button(
            label="Отмена", style=discord.ButtonStyle.danger, emoji="✖️", row=2
        )
        cancel.callback = self._cancel
        self.add_item(cancel)

    async def _back(self, interaction: discord.Interaction) -> None:
        if not await self.interaction_check(interaction):
            return
        feeds = await _get_feeds(self.guild_id)
        view = FilterSourceSelectView(self.bot, self.guild_id, self.owner_id, feeds)
        await interaction.response.edit_message(
            embed=create_embed(
                title="Выбор сообщества (subreddit)",
                description="Выберите сообщество, для которого нужно настроить фильтры.",
                guild=interaction.guild,
                bot=self.bot,
            ),
            view=view,
        )

    async def _get_feed(self) -> RedditFeed:
        async with get_session() as session:
            feed = await session.get(RedditFeed, self.feed_id)
            if feed is None or feed.guild_id != self.guild_id:
                raise RuntimeError("Reddit source no longer exists")
            return feed

    def make_embed(self) -> discord.Embed:
        chosen = self.pending or set()
        labels = [CATEGORY_NAMES[key] for key in sorted(chosen)]
        embed = create_embed(
            title=f"REDDIT • ФИЛЬТРЫ • r/{self.subreddit}",
            description=(
                "Изменения пока не сохранены. Нажмите **Сохранить**, чтобы применить их. "
                "Выберите готовый профиль или отметьте категории вручную.\n\n"
                + (
                    "\n".join(f"• {label}" for label in labels)
                    if labels
                    else "Дополнительные категории не выбраны."
                )
                + "\n\nКритические хотфиксы и официально подтверждённые инциденты остаются включёнными."
            ),
            bot=self.bot,
        )
        embed.add_field(
            name="Несохранённые изменения",
            value=f"`{len(chosen)}/{len(CATEGORY_LABELS)}` категорий включено",
            inline=False,
        )
        return embed

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.guild_id != self.guild_id or not can_manage_reddit(interaction):
            await interaction.response.send_message(
                embed=create_embed(
                    title="⛔ Доступ запрещён",
                    description="Доступ запрещён.",
                    guild=interaction.guild,
                ),
                ephemeral=True,
            )
            return False
        return True

    async def _categories_changed(self, interaction: discord.Interaction) -> None:
        if not await self.interaction_check(interaction):
            return
        self.pending = set(self.category_select.values)
        view = FilterEditorView(
            self.bot, self.guild_id, self.owner_id, await self._get_feed(), pending=self.pending
        )
        await interaction.response.edit_message(embed=view.make_embed(), view=view)

    async def _save(self, interaction: discord.Interaction) -> None:
        if not await self.interaction_check(interaction):
            return
        async with get_session() as session:
            feed = await session.get(RedditFeed, self.feed_id)
            if feed is None or feed.guild_id != self.guild_id:
                await interaction.response.send_message(
                    embed=create_embed(
                        title="⚠️ Недоступно",
                        description="Источник больше не существует.",
                        guild=interaction.guild,
                    ),
                    ephemeral=True,
                )
                return
            feed.filter_categories_json = json.dumps(sorted(self.pending or set()))
            session.add(feed)
            await session.commit()
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                embed=create_embed(
                    title="⚠️ Не удалось выполнить действие",
                    description="Эта панель доступна только на сервере.",
                    guild=interaction.guild,
                ),
                ephemeral=True,
            )
            return
        dashboard = RedditDashboardView(self.bot, self.guild_id, self.owner_id, "filters")
        feeds = await _get_feeds(self.guild_id)
        snapshot = await asyncio.to_thread(_read_parser_snapshot, self.guild_id)
        await interaction.response.edit_message(
            embed=_dashboard_embed("filters", guild, self.bot, feeds, snapshot),
            view=dashboard,
        )

    async def _cancel(self, interaction: discord.Interaction) -> None:
        if not await self.interaction_check(interaction):
            return
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                embed=create_embed(
                    title="⚠️ Не удалось выполнить действие",
                    description="Эта панель доступна только на сервере.",
                    guild=interaction.guild,
                ),
                ephemeral=True,
            )
            return
        dashboard = RedditDashboardView(self.bot, self.guild_id, self.owner_id, "filters")
        feeds = await _get_feeds(self.guild_id)
        snapshot = await asyncio.to_thread(_read_parser_snapshot, self.guild_id)
        await interaction.response.edit_message(
            embed=_dashboard_embed("filters", guild, self.bot, feeds, snapshot),
            view=dashboard,
        )


class FlairSourceSelectView(discord.ui.View):
    def __init__(
        self,
        bot: commands.Bot,
        guild_id: int,
        owner_id: int,
        feeds: list[RedditFeed],
    ):
        super().__init__(timeout=300)
        self.bot = bot
        self.guild_id = guild_id
        self.owner_id = owner_id
        options = [
            discord.SelectOption(
                label=f"r/{feed.subreddit}"[:100],
                value=str(feed.id),
            )
            for feed in feeds[:25]
            if feed.id is not None
        ]
        self.selector = discord.ui.Select(
            placeholder="Выберите subreddit",
            min_values=1,
            max_values=1,
            options=options,
            row=0,
        )
        self.selector.callback = self._selected
        self.add_item(self.selector)
        back = discord.ui.Button(
            label="Назад",
            style=discord.ButtonStyle.secondary,
            emoji="↩️",
            row=1,
        )
        back.callback = self._back
        self.add_item(back)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.guild_id != self.guild_id or not can_manage_reddit(interaction):
            await interaction.response.send_message(
                embed=create_embed(
                    title="⛔ Доступ запрещён",
                    description="Доступ запрещён.",
                    guild=interaction.guild,
                ),
                ephemeral=True,
            )
            return False
        return True

    async def _back(self, interaction: discord.Interaction) -> None:
        if await self.interaction_check(interaction):
            await _return_to_dashboard(
                interaction,
                self.bot,
                self.guild_id,
                self.owner_id,
                "flair",
            )

    async def _selected(self, interaction: discord.Interaction) -> None:
        if not await self.interaction_check(interaction):
            return
        feed_id = int(self.selector.values[0])
        async with get_session() as session:
            feed = await session.get(RedditFeed, feed_id)
            if feed is None or feed.guild_id != self.guild_id:
                await interaction.response.send_message(
                    embed=create_embed(
                        title="⚠️ Источник недоступен",
                        description="Источник больше не существует. Обновите список источников и попробуйте снова.",
                        guild=interaction.guild,
                    ),
                    ephemeral=True,
                )
                return
        snapshot = await asyncio.to_thread(_read_parser_snapshot, self.guild_id)
        tags = list(
            dict.fromkeys(
                [
                    *default_flair_catalog(feed.subreddit),
                    *snapshot.get("flair_catalog", {}).get(feed.subreddit.casefold(), []),
                ]
            )
        )
        view = FlairEditorView(
            self.bot,
            self.guild_id,
            self.owner_id,
            feed,
            tags,
        )
        await interaction.response.edit_message(
            embed=view.make_embed(),
            view=view,
        )


class FlairEditorView(discord.ui.View):
    PAGE_SIZE = 25

    def __init__(
        self,
        bot: commands.Bot,
        guild_id: int,
        owner_id: int,
        feed: RedditFeed,
        tags: list[str],
        *,
        pending_disabled: set[str] | None = None,
        page: int = 0,
    ):
        super().__init__(timeout=600)
        if feed.id is None:
            raise ValueError("Reddit source must be persisted before editing flair")
        self.bot = bot
        self.guild_id = guild_id
        self.owner_id = owner_id
        self.feed_id = feed.id
        self.subreddit = feed.subreddit
        self.tags = list(dict.fromkeys(tags))
        self.pending_disabled = (
            set(pending_disabled)
            if pending_disabled is not None
            else set(
                disabled_flairs_for_editor(feed.allowed_flairs_json, self.tags, self.subreddit)
            )
        )
        self.page = min(
            max(page, 0),
            max(0, (len(self.tags) - 1) // self.PAGE_SIZE),
        )
        self._build_items()

    def _page_tags(self) -> list[str]:
        start = self.page * self.PAGE_SIZE
        return self.tags[start : start + self.PAGE_SIZE]

    def _build_items(self) -> None:
        self.clear_items()
        page_tags = self._page_tags()
        if page_tags:
            self.tag_select = discord.ui.Select(
                placeholder="Выберите включённые flair на этой странице",
                min_values=0,
                max_values=len(page_tags),
                row=0,
                options=[
                    discord.SelectOption(
                        label=tag[:100],
                        value=tag,
                        default=normalize_flair(tag) not in self.pending_disabled,
                    )
                    for tag in page_tags
                ],
            )
            self.tag_select.callback = self._tags_changed
            self.add_item(self.tag_select)

        page_count = max(1, (len(self.tags) + self.PAGE_SIZE - 1) // self.PAGE_SIZE)
        previous = discord.ui.Button(
            label="← Назад",
            style=discord.ButtonStyle.secondary,
            row=1,
            disabled=self.page <= 0,
        )
        previous.callback = self._previous
        self.add_item(previous)
        next_button = discord.ui.Button(
            label="Вперёд →",
            style=discord.ButtonStyle.secondary,
            row=1,
            disabled=self.page + 1 >= page_count,
        )
        next_button.callback = self._next
        self.add_item(next_button)

        enable = discord.ui.Button(
            label="Включить все",
            style=discord.ButtonStyle.success,
            emoji="✅",
            row=2,
            disabled=not self.tags,
        )
        enable.callback = self._enable_all
        self.add_item(enable)
        disable = discord.ui.Button(
            label="Отключить все",
            style=discord.ButtonStyle.danger,
            emoji="⛔",
            row=2,
            disabled=not self.tags,
        )
        disable.callback = self._disable_all
        self.add_item(disable)

        save = discord.ui.Button(
            label="Сохранить",
            style=discord.ButtonStyle.primary,
            row=3,
        )
        save.callback = self._save
        self.add_item(save)
        cancel = discord.ui.Button(
            label="Отмена",
            style=discord.ButtonStyle.secondary,
            row=3,
        )
        cancel.callback = self._cancel
        self.add_item(cancel)
        defaults = discord.ui.Button(
            label="По умолчанию",
            style=discord.ButtonStyle.secondary,
            emoji="♻️",
            row=4,
        )
        defaults.callback = self._reset_defaults
        self.add_item(defaults)

        back = discord.ui.Button(
            label="К сообществам",
            style=discord.ButtonStyle.secondary,
            emoji="📚",
            row=4,
        )
        back.callback = self._back
        self.add_item(back)

    def make_embed(self) -> discord.Embed:
        page_count = max(1, (len(self.tags) + self.PAGE_SIZE - 1) // self.PAGE_SIZE)
        enabled = sum(1 for tag in self.tags if normalize_flair(tag) not in self.pending_disabled)
        description = (
            "Отключённые теги блокируют публикации с ними, кроме важных материалов, "
            "которые подтверждены классификатором. Неизвестные и отсутствующие теги "
            "пропускаются; включённый flair не гарантирует публикацию.\n\n"
            "Кнопка **По умолчанию** восстанавливает рекомендуемый профиль этого сообщества. "
            "Изменения применятся после нажатия **Сохранить**."
        )
        if not self.tags:
            description += (
                "\n\nВ RSS пока не обнаружены flair. После следующего цикла парсера "
                "откройте этот раздел снова."
            )
        embed = create_embed(
            title=f"REDDIT • FLAIR • r/{self.subreddit}",
            description=description,
            bot=self.bot,
        )
        embed.add_field(
            name="Состояние",
            value=(f"Включено {enabled}/{len(self.tags)} • Отключено {len(self.tags) - enabled}"),
            inline=True,
        )
        embed.add_field(
            name="Страница",
            value=f"{self.page + 1}/{page_count}",
            inline=True,
        )
        return embed

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.guild_id != self.guild_id or not can_manage_reddit(interaction):
            await interaction.response.send_message(
                embed=create_embed(
                    title="⛔ Доступ запрещён",
                    description="Доступ запрещён.",
                    guild=interaction.guild,
                ),
                ephemeral=True,
            )
            return False
        return True

    async def _refresh(
        self,
        interaction: discord.Interaction,
        page: int | None = None,
    ) -> None:
        if not await self.interaction_check(interaction):
            return
        if page is not None:
            self.page = min(
                max(page, 0),
                max(0, (len(self.tags) - 1) // self.PAGE_SIZE),
            )
        self._build_items()
        await interaction.response.edit_message(
            embed=self.make_embed(),
            view=self,
        )

    async def _tags_changed(self, interaction: discord.Interaction) -> None:
        if not await self.interaction_check(interaction):
            return
        selected = set(self.tag_select.values)
        for tag in self._page_tags():
            normalized = normalize_flair(tag)
            if tag in selected:
                self.pending_disabled.discard(normalized)
            else:
                self.pending_disabled.add(normalized)
        await self._refresh(interaction)

    async def _previous(self, interaction: discord.Interaction) -> None:
        await self._refresh(interaction, self.page - 1)

    async def _next(self, interaction: discord.Interaction) -> None:
        await self._refresh(interaction, self.page + 1)

    async def _reset_defaults(self, interaction: discord.Interaction) -> None:
        if not await self.interaction_check(interaction):
            return
        self.pending_disabled = set(default_disabled_flairs(self.subreddit))
        await self._refresh(interaction)

    async def _enable_all(self, interaction: discord.Interaction) -> None:
        if not await self.interaction_check(interaction):
            return
        self.pending_disabled.clear()
        await self._refresh(interaction)

    async def _disable_all(self, interaction: discord.Interaction) -> None:
        if not await self.interaction_check(interaction):
            return
        self.pending_disabled.update(normalize_flair(tag) for tag in self.tags)
        await self._refresh(interaction)

    async def _save(self, interaction: discord.Interaction) -> None:
        if not await self.interaction_check(interaction):
            return
        async with get_session() as session:
            feed = await session.get(RedditFeed, self.feed_id)
            if feed is None or feed.guild_id != self.guild_id:
                await interaction.response.send_message(
                    embed=create_embed(
                        title="⚠️ Источник недоступен",
                        description="Источник больше не существует. Обновите панель и попробуйте снова.",
                        guild=interaction.guild,
                        bot=self.bot,
                    ),
                    ephemeral=True,
                )
                return
            feed.allowed_flairs_json = json.dumps(
                {
                    "disabled": sorted(self.pending_disabled),
                    "known": list(dict.fromkeys(self.tags)),
                },
                ensure_ascii=False,
            )
            session.add(feed)
            await session.commit()
        await _return_to_dashboard(
            interaction,
            self.bot,
            self.guild_id,
            self.owner_id,
            "flair",
        )

    async def _cancel(self, interaction: discord.Interaction) -> None:
        if await self.interaction_check(interaction):
            await _return_to_dashboard(
                interaction,
                self.bot,
                self.guild_id,
                self.owner_id,
                "flair",
            )

    async def _back(self, interaction: discord.Interaction) -> None:
        if not await self.interaction_check(interaction):
            return
        feeds = await _get_feeds(self.guild_id)
        view = FlairSourceSelectView(
            self.bot,
            self.guild_id,
            self.owner_id,
            feeds,
        )
        await interaction.response.edit_message(
            embed=create_embed(
                title="Выбор сообщества для настройки flair",
                description="Выберите subreddit.",
                guild=interaction.guild,
                bot=self.bot,
            ),
            view=view,
        )


class TestClassificationModal(discord.ui.Modal, title="Проверка классификации Reddit"):
    title_input = discord.ui.TextInput(
        label="Заголовок публикации",
        placeholder="Официальное обновление: новый персонаж и изменения баланса",
        max_length=512,
    )
    summary_input = discord.ui.TextInput(
        label="Текст публикации / краткое описание",
        style=discord.TextStyle.paragraph,
        required=False,
        max_length=1500,
    )

    def __init__(self, bot: commands.Bot, guild: discord.Guild | None):
        super().__init__(timeout=300)
        self.bot = bot
        self.guild = guild

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not can_manage_reddit(interaction):
            await interaction.response.send_message(
                embed=create_embed(
                    title="⛔ Доступ запрещён",
                    description="Доступ запрещён.",
                    guild=interaction.guild,
                ),
                ephemeral=True,
            )
            return
        entry = FeedEntry(
            id="preview",
            title=str(self.title_input.value),
            url="https://www.reddit.com/r/preview/",
            summary=str(self.summary_input.value or ""),
            author="preview",
            published=None,
            image_url=None,
            categories=(),
        )
        result = classify_entry(entry)
        embed = create_reddit_embed(
            {
                "title": entry.title,
                "summary": entry.summary,
                "url": entry.url,
                "subreddit": "Preview",
                "post_id": "preview",
                "author": "preview",
            },
            self.guild,
            self.bot,
        )
        category_labels = ", ".join(
            CATEGORY_NAMES.get(name, name) for name in sorted(result.categories)
        )
        embed.add_field(
            name="Результат проверки",
            value=(
                f"**{'ПРИНЯТО' if result.relevant else 'ОТКЛОНЕНО'}**\n"
                f"Приоритет: {priority_for_categories(result.categories)}\n"
                f"Категории: {category_labels}\n"
                f"Причина: {result.reason[:700]}"
            ),
            inline=False,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)


class RedditCommandsCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(name="reddit", description="Открыть панель управления Reddit Jersey")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.check(can_manage_reddit)
    async def reddit(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            return
        feeds = await _get_feeds(interaction.guild.id)
        snapshot = await asyncio.to_thread(_read_parser_snapshot, interaction.guild.id)
        embed = _dashboard_embed("overview", interaction.guild, self.bot, feeds, snapshot)
        view = RedditDashboardView(self.bot, interaction.guild.id, interaction.user.id, "overview")
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(RedditCommandsCog(bot))

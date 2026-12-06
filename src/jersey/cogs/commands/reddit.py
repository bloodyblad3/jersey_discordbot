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
from jersey.reddit_parser.relevance import classify_entry, priority_for_categories
from jersey.utils.embeds import create_embed, create_reddit_embed
from jersey.utils.subreddit import normalize_subreddit

log = logging.getLogger(__name__)

CATEGORY_LABELS: tuple[tuple[str, str], ...] = (
    ("OFFICIAL_NEWS", "Official news"),
    ("ANNOUNCEMENT", "Announcements"),
    ("UPDATE", "Game updates"),
    ("PATCH_NOTES", "Patch notes & balance"),
    ("LEAK", "Leaks"),
    ("DATAMINE", "Datamines"),
    ("GAME_DISCOVERY", "Game discoveries"),
    ("UPCOMING_CONTENT", "Upcoming content"),
    ("BUG_FIXES", "Bugs & exploits"),
    ("KNOWN_ISSUES", "Known issues"),
    ("HOTFIX", "Hotfixes"),
    ("GAMEPLAY_FINDING", "Gameplay discoveries"),
    ("ESPORTS_NEWS", "Esports news"),
    ("ROSTER_CHANGE", "Roster changes"),
    ("GUIDE", "Useful guides with new information"),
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


def _dashboard_embed(
    section: str,
    guild: discord.Guild,
    bot: commands.Bot,
    feeds: list[RedditFeed],
    snapshot: dict[str, Any],
) -> discord.Embed:
    titles = {
        "overview": "REDDIT CONTROL CENTER",
        "sources": "REDDIT • SOURCES",
        "filters": "REDDIT • FILTERS",
        "statistics": "REDDIT • STATISTICS",
        "flair": "REDDIT • FLAIR AVAILABILITY",
        "logs": "REDDIT • RECENT DECISIONS",
        "diagnostics": "REDDIT • DIAGNOSTICS",
    }
    embed = create_embed(
        title=titles.get(section, "REDDIT CONTROL CENTER"),
        guild=guild,
        bot=bot,
    )
    active = sum(feed.enabled for feed in feeds)
    if section == "overview":
        queue = snapshot.get("queue", {})
        stats = snapshot.get("stats", {})
        embed.description = (
            "RSS monitoring and delivery status. This panel reads local state only; "
            "opening it does not contact Reddit or the RSS provider."
        )
        embed.add_field(
            name="RSS polling",
            value=f"• Interval: `{settings.reddit_poll_interval_minutes} min`\n"
            f"• Last attempt: `{snapshot.get('last_attempt') or '—'}`\n"
            f"• Last success: `{snapshot.get('last_success') or '—'}`",
            inline=False,
        )
        embed.add_field(
            name="Sources",
            value=f"`{active}` active / `{len(feeds)}` configured",
            inline=True,
        )
        embed.add_field(
            name="Decisions • 7 days",
            value=f"ACCEPT `{stats.get('accepted', 0)}`\nREJECT `{stats.get('rejected', 0)}`",
            inline=True,
        )
        embed.add_field(
            name="Delivery queue",
            value=(
                f"Pending `{queue.get('pending', 0)}` • "
                f"Leased `{queue.get('leased', 0)}`\n"
                f"Sent `{queue.get('sent', 0)}` • Failed `{queue.get('failed', 0)}`"
            ),
            inline=False,
        )
        embed.add_field(
            name="Parser database",
            value="Available" if snapshot.get("available") else "Not created yet",
            inline=True,
        )
        embed.add_field(
            name="RSS credential",
            value="Configured" if settings.redlisten_key else "Missing",
            inline=True,
        )
        monthly_usage = int(snapshot.get("monthly_usage", 0))
        embed.add_field(
            name="Redlisten monthly requests",
            value=f"`{monthly_usage}/950` • remaining `{max(0, 950 - monthly_usage)}`",
            inline=True,
        )
        if snapshot.get("last_error"):
            embed.add_field(
                name="Latest RSS error", value=str(snapshot["last_error"])[:900], inline=False
            )
    elif section == "sources":
        embed.description = "Manage the four game communities and their delivery destinations."
        if not feeds:
            embed.description += "\n\nNo sources are configured yet. Use **Add source** below."
        subreddit_stats = snapshot.get("subreddit_stats", {})
        published_stats = snapshot.get("published_by_subreddit", {})
        for feed in feeds[:20]:
            channel = guild.get_channel(feed.channel_id)
            state = "🟢 Enabled" if feed.enabled else "⚫ Disabled"
            destination = channel.mention if channel else "⚠️ Channel unavailable"
            counts = subreddit_stats.get(feed.subreddit.lower(), {})
            accepted = counts.get("accept", 0)
            rejected = counts.get("reject", 0)
            published = published_stats.get(feed.subreddit.lower(), 0)
            embed.add_field(
                name=f"r/{feed.subreddit} • {state}",
                value=(
                    f"Destination: {destination}\n"
                    f"30 days: found `{accepted + rejected}` • "
                    f"accepted `{accepted}` • rejected `{rejected}` • "
                    f"published `{published}`"
                ),
                inline=True,
            )
        if len(feeds) > 20:
            embed.set_footer(text=f"Showing 20 of {len(feeds)} sources")
    elif section == "filters":
        embed.description = (
            "Category policy is independent for each subreddit. A post must first pass "
            "the content classifier; enabled categories then decide whether it is queued.\n\n"
            "**Presets:** Recommended, News only, News + Leaks, Everything important.\n"
            "Critical hotfixes and officially acknowledged service incidents remain visible."
        )
        for feed in feeds[:20]:
            categories = _parse_categories(feed.filter_categories_json)
            label = (
                "All categories"
                if categories is None
                else (
                    ", ".join(CATEGORY_NAMES[item] for item in sorted(categories))
                    or "No categories"
                )
            )
            embed.add_field(
                name=f"r/{feed.subreddit}",
                value=f"{'Enabled' if feed.enabled else 'Disabled'} • {label[:700]}",
                inline=False,
            )
    elif section == "statistics":
        periods = snapshot.get("stats_by_period", {})
        for days, label in ((1, "24 hours"), (7, "7 days"), (30, "30 days")):
            values = periods.get(str(days), {})
            embed.add_field(
                name=label,
                value=(
                    f"Found `{values.get('found', 0)}` • "
                    f"Accepted `{values.get('accepted', 0)}`\n"
                    f"Rejected `{values.get('rejected', 0)}` • "
                    f"Published `{values.get('published', 0)}`"
                ),
                inline=True,
            )
        subreddit_stats = snapshot.get("subreddit_stats", {})
        if subreddit_stats:
            distribution = [
                f"**r/{name}** — ACCEPT `{values.get('accept', 0)}`, "
                f"REJECT `{values.get('reject', 0)}`"
                for name, values in sorted(subreddit_stats.items())
            ]
            embed.add_field(
                name="By subreddit • 30 days",
                value="\n".join(distribution)[:1024],
                inline=False,
            )
        category_stats = snapshot.get("category_stats", {})
        if category_stats:
            distribution = sorted(category_stats.items(), key=lambda item: item[1], reverse=True)[
                :10
            ]
            embed.add_field(
                name="By category • 30 days",
                value="\n".join(
                    f"{CATEGORY_NAMES.get(name, name)}: `{count}`" for name, count in distribution
                )[:1024],
                inline=False,
            )
    elif section == "flair":
        embed.description = (
            "**Flair controls are not safely available through the current RSS source.**\n\n"
            "The current Redlisten RSS response does not expose a dependable Reddit post-flair "
            "field. Its Atom/RSS categories can describe the feed or subreddit and must not be "
            "treated as post flair. The bot therefore does not invent a flair list or apply "
            "misleading allow/deny rules.\n\n"
            "When the provider supplies actual post-flair metadata, it can be added as a "
            "separate policy layer without changing the content classifier."
        )
    elif section == "logs":
        recent = snapshot.get("recent", [])
        if not recent:
            embed.description = (
                "No classification history is available yet. The parser records recent "
                "ACCEPT/REJECT decisions after the updated parser has run."
            )
        else:
            for item in recent[:10]:
                decision = "🟢 ACCEPT" if item["decision"] == "ACCEPT" else "🔴 REJECT"
                categories = ", ".join(item["categories"]) or "OTHER"
                priority = priority_for_categories(item["categories"])
                value = f"{decision} • {priority} • {categories}\n{item['reason'][:180]}"
                embed.add_field(
                    name=f"r/{item['subreddit']} • {item['title'][:180]}",
                    value=value[:1000],
                    inline=False,
                )
    elif section == "diagnostics":
        queue = snapshot.get("queue", {})
        embed.description = (
            f"Parser DB: {'available' if snapshot.get('available') else 'not created'}\n"
            f"RSS key: {'configured' if settings.redlisten_key else 'missing'}\n"
            f"Polling interval: {settings.reddit_poll_interval_minutes} minutes\n"
            f"Active sources: {active}/{len(feeds)}"
        )
        embed.add_field(
            name="Queue",
            value="\n".join(f"{key}: `{value}`" for key, value in sorted(queue.items())) or "Empty",
            inline=True,
        )
        embed.add_field(
            name="Last successful check",
            value=str(snapshot.get("last_success") or "No successful check recorded"),
            inline=True,
        )
        if snapshot.get("last_error"):
            embed.add_field(
                name="Last error", value=str(snapshot["last_error"])[:1000], inline=False
            )
        if snapshot.get("error"):
            embed.add_field(name="Database warning", value=str(snapshot["error"]), inline=False)
    return embed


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
                "У вас нет прав на управление Reddit этой гильдии.", ephemeral=True
            )
            return False
        return True

    async def render(self, interaction: discord.Interaction, section: str | None = None) -> None:
        self.section = section or self.section
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "Эта панель доступна только на сервере.", ephemeral=True
            )
            return
        feeds = await _get_feeds(self.guild_id)
        snapshot = await asyncio.to_thread(_read_parser_snapshot, self.guild_id)
        embed = _dashboard_embed(self.section, guild, self.bot, feeds, snapshot)
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="Overview", style=discord.ButtonStyle.primary, row=0)
    async def overview(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.render(interaction, "overview")

    @discord.ui.button(label="Sources", style=discord.ButtonStyle.secondary, row=0)
    async def sources(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.render(interaction, "sources")

    @discord.ui.button(label="Filters", style=discord.ButtonStyle.secondary, row=0)
    async def filters(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.render(interaction, "filters")

    @discord.ui.button(label="Statistics", style=discord.ButtonStyle.secondary, row=0)
    async def statistics(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.render(interaction, "statistics")

    @discord.ui.button(label="Flair", style=discord.ButtonStyle.secondary, row=1)
    async def flair(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.render(interaction, "flair")

    @discord.ui.button(label="Logs", style=discord.ButtonStyle.secondary, row=0)
    async def logs(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.render(interaction, "logs")

    @discord.ui.button(label="Diagnostics", style=discord.ButtonStyle.secondary, row=1)
    async def diagnostics(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await self.render(interaction, "diagnostics")

    @discord.ui.button(label="Add source", style=discord.ButtonStyle.success, row=1)
    async def add_source(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(
            AddSourceModal(self.bot, self.guild_id, self.owner_id)
        )

    @discord.ui.button(label="Enable / disable", style=discord.ButtonStyle.secondary, row=1)
    async def toggle_source(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await _show_source_action(interaction, self.bot, self.guild_id, self.owner_id, "toggle")

    @discord.ui.button(label="Change channel", style=discord.ButtonStyle.secondary, row=1)
    async def change_channel(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await _show_source_action(interaction, self.bot, self.guild_id, self.owner_id, "channel")

    @discord.ui.button(label="Remove source", style=discord.ButtonStyle.danger, row=2)
    async def remove_source(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await _show_source_action(interaction, self.bot, self.guild_id, self.owner_id, "remove")

    @discord.ui.button(label="Edit category policy", style=discord.ButtonStyle.secondary, row=2)
    async def edit_filters(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        feeds = await _get_feeds(self.guild_id)
        if not feeds:
            await interaction.response.send_message("Сначала добавьте subreddit.", ephemeral=True)
            return
        view = FilterSourceSelectView(self.bot, self.guild_id, self.owner_id, feeds)
        embed = create_embed(
            title="Choose subreddit",
            description="Select the community whose category policy you want to edit.",
            guild=interaction.guild,
            bot=self.bot,
        )
        await interaction.response.edit_message(embed=embed, view=view)

    @discord.ui.button(label="Test classification", style=discord.ButtonStyle.secondary, row=2)
    async def test_classification(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await interaction.response.send_modal(TestClassificationModal(self.bot, interaction.guild))

    @discord.ui.button(label="Reset configuration", style=discord.ButtonStyle.danger, row=2)
    async def reset_configuration(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        view = ResetConfigurationView(self.bot, self.guild_id, self.owner_id)
        embed = create_embed(
            title="Confirm Reddit reset",
            description=(
                "This restores recommended category filters and re-enables configured sources. "
                "Channel destinations, delivery history, deduplication state and queued posts "
                "will **not** be deleted."
            ),
            guild=interaction.guild,
            bot=self.bot,
        )
        await interaction.response.edit_message(embed=embed, view=view)

    @discord.ui.button(label="Test delivery", style=discord.ButtonStyle.secondary, row=2)
    async def test_delivery(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await _show_source_action(
            interaction, self.bot, self.guild_id, self.owner_id, "test"
        )


class ResetConfigurationView(discord.ui.View):
    def __init__(self, bot: commands.Bot, guild_id: int, owner_id: int):
        super().__init__(timeout=180)
        self.bot = bot
        self.guild_id = guild_id
        self.owner_id = owner_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.guild_id != self.guild_id or not can_manage_reddit(interaction):
            await interaction.response.send_message("Доступ запрещён.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Confirm reset", style=discord.ButtonStyle.danger, row=0)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        async with get_session() as session:
            feeds = (
                await session.exec(
                    select(RedditFeed).where(RedditFeed.guild_id == self.guild_id)
                )
            ).all()
            for feed in feeds:
                feed.enabled = True
                feed.filter_categories_json = "null"
                session.add(feed)
            await session.commit()
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "Эта панель доступна только на сервере.", ephemeral=True
            )
            return
        dashboard = RedditDashboardView(self.bot, self.guild_id, self.owner_id, "overview")
        current_feeds = await _get_feeds(self.guild_id)
        snapshot = await asyncio.to_thread(_read_parser_snapshot, self.guild_id)
        await interaction.response.edit_message(
            embed=_dashboard_embed("overview", guild, self.bot, current_feeds, snapshot),
            view=dashboard,
        )

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary, row=0)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "Эта панель доступна только на сервере.", ephemeral=True
            )
            return
        dashboard = RedditDashboardView(self.bot, self.guild_id, self.owner_id, "overview")
        feeds = await _get_feeds(self.guild_id)
        snapshot = await asyncio.to_thread(_read_parser_snapshot, self.guild_id)
        await interaction.response.edit_message(
            embed=_dashboard_embed("overview", guild, self.bot, feeds, snapshot),
            view=dashboard,
        )


class AddSourceModal(discord.ui.Modal, title="Add Reddit source"):
    subreddit = discord.ui.TextInput(
        label="Subreddit name",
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
            await interaction.response.send_message("Доступ запрещён.", ephemeral=True)
            return
        subreddit = normalize_subreddit(str(self.subreddit.value))
        if not subreddit:
            await interaction.response.send_message("Некорректное имя subreddit.", ephemeral=True)
            return
        view = ChannelSelectView(
            self.bot, self.guild_id, self.owner_id, subreddit=subreddit, mode="add"
        )
        await interaction.response.send_message(
            f"Выберите канал для r/{subreddit}.", view=view, ephemeral=True
        )


class ChannelSelectView(discord.ui.View):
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
            placeholder="Select a text or announcement channel",
            channel_types=[discord.ChannelType.text, discord.ChannelType.news],
            min_values=1,
            max_values=1,
        )
        self.channel_select.callback = self._selected
        self.add_item(self.channel_select)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.guild_id != self.guild_id or not can_manage_reddit(interaction):
            await interaction.response.send_message("Доступ запрещён.", ephemeral=True)
            return False
        return True

    async def _selected(self, interaction: discord.Interaction) -> None:
        channel = self.channel_select.values[0]
        if interaction.guild is None or interaction.guild.id != self.guild_id:
            await interaction.response.send_message(
                "Канал должен принадлежать этому серверу.", ephemeral=True
            )
            return
        target_channel = interaction.guild.get_channel(channel.id)
        bot_member = interaction.guild.me
        if not isinstance(target_channel, discord.TextChannel) or bot_member is None:
            await interaction.response.send_message(
                "Не удалось проверить выбранный текстовый канал.", ephemeral=True
            )
            return
        channel_permissions = target_channel.permissions_for(bot_member)
        if not channel_permissions.send_messages or not channel_permissions.embed_links:
            await interaction.response.send_message(
                "У бота нет прав Send Messages и Embed Links в этом канале.",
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
            title="Reddit source saved",
            description=f"r/{self.subreddit} → <#{channel.id}>",
            guild=interaction.guild,
            bot=self.bot,
        )
        dashboard = RedditDashboardView(self.bot, self.guild_id, self.owner_id, "sources")
        await interaction.response.edit_message(embed=embed, view=dashboard)


class SourceActionView(discord.ui.View):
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
                description=("Enabled" if feed.enabled else "Disabled"),
            )
            for feed in feeds[:25]
        ]
        self.selector = discord.ui.Select(
            placeholder="Select a subreddit",
            min_values=1,
            max_values=1,
            options=options,
        )
        self.selector.callback = self._selected
        self.add_item(self.selector)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.guild_id != self.guild_id or not can_manage_reddit(interaction):
            await interaction.response.send_message("Доступ запрещён.", ephemeral=True)
            return False
        return True

    async def _selected(self, interaction: discord.Interaction) -> None:
        feed_id = int(self.selector.values[0])
        async with get_session() as session:
            feed = await session.get(RedditFeed, feed_id)
            if feed is None or feed.guild_id != self.guild_id:
                await interaction.response.send_message(
                    "Источник больше не существует.", ephemeral=True
                )
                return
            if self.action == "toggle":
                feed.enabled = not feed.enabled
                session.add(feed)
                result = f"r/{feed.subreddit}: {'enabled' if feed.enabled else 'disabled'}"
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
                        title="Change delivery channel",
                        description=f"Choose a new destination for r/{subreddit}.",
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
                result = f"r/{feed.subreddit} removed"
                await session.delete(feed)
                await session.commit()
        if self.action == "test":
            guild = interaction.guild
            if guild is None:
                await interaction.response.send_message(
                    "Эта панель доступна только на сервере.", ephemeral=True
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
                        title="Test delivery failed",
                        description="The configured destination is unavailable or not messageable.",
                        guild=guild,
                        bot=self.bot,
                    ),
                    view=dashboard,
                )
                return
            await interaction.response.defer()
            test_embed = create_reddit_embed(
                {
                    "title": "Jersey Reddit test delivery",
                    "summary": (
                        "This is a test message. It does not change RSS cursors, "
                        "the parser queue, or Reddit delivery history."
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
                description = f"Test message sent to <#{channel_id}>. Parser and delivery history were not modified."
            except (discord.Forbidden, discord.NotFound, discord.HTTPException) as error:
                description = f"Discord rejected the test message: {type(error).__name__}"
            await interaction.edit_original_response(
                embed=create_embed(
                    title="Reddit delivery test",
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
                title="Reddit source updated",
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
        await interaction.response.send_message("Нет настроенных источников.", ephemeral=True)
        return
    view = SourceActionView(bot, guild_id, owner_id, action, feeds)
    await interaction.response.edit_message(
        embed=create_embed(
            title="Select source",
            description="Выберите subreddit для выполнения операции.",
            guild=interaction.guild,
            bot=bot,
        ),
        view=view,
    )


class FilterSourceSelectView(discord.ui.View):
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
                description=("Enabled" if feed.enabled else "Disabled"),
            )
            for feed in feeds[:25]
        ]
        self.selector = discord.ui.Select(
            placeholder="Choose subreddit to configure",
            min_values=1,
            max_values=1,
            options=options,
        )
        self.selector.callback = self._selected
        self.add_item(self.selector)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.guild_id != self.guild_id or not can_manage_reddit(interaction):
            await interaction.response.send_message("Доступ запрещён.", ephemeral=True)
            return False
        return True

    async def _selected(self, interaction: discord.Interaction) -> None:
        feed_id = int(self.selector.values[0])
        async with get_session() as session:
            feed = await session.get(RedditFeed, feed_id)
            if feed is None or feed.guild_id != self.guild_id:
                await interaction.response.send_message(
                    "Источник больше не существует.", ephemeral=True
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
            configured = _parse_categories(feed.filter_categories_json)
            self.pending = set(RECOMMENDED_CATEGORIES) if configured is None else configured
        else:
            self.pending = set(pending)
        self._build_items()

    def _build_items(self) -> None:
        self.clear_items()
        options = [
            discord.SelectOption(
                label=label,
                value=key,
                default=key in (self.pending or set()),
            )
            for key, label in CATEGORY_LABELS
        ]
        self.category_select = discord.ui.Select(
            placeholder="Choose allowed content categories",
            min_values=0,
            max_values=len(CATEGORY_LABELS),
            options=options,
            row=0,
        )
        self.category_select.callback = self._categories_changed
        self.add_item(self.category_select)

        for label, preset, row in (
            ("Recommended", "recommended", 1),
            ("News only", "news", 1),
            ("News + Leaks", "news_leaks", 1),
            ("Everything important", "important", 2),
        ):
            button = discord.ui.Button(label=label, style=discord.ButtonStyle.secondary, row=row)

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

        save = discord.ui.Button(label="Save", style=discord.ButtonStyle.success, row=2)
        save.callback = self._save
        self.add_item(save)
        cancel = discord.ui.Button(label="Cancel", style=discord.ButtonStyle.danger, row=2)
        cancel.callback = self._cancel
        self.add_item(cancel)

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
            title=f"REDDIT • FILTER POLICY • r/{self.subreddit}",
            description=(
                "Changes are staged locally until **Save** is pressed. "
                "Use a preset or select individual categories below.\n\n"
                + (
                    "\n".join(f"• {label}" for label in labels)
                    if labels
                    else "No optional categories selected."
                )
                + "\n\nHotfixes and officially acknowledged service incidents remain enabled."
            ),
            bot=self.bot,
        )
        embed.add_field(
            name="Unsaved changes",
            value=f"`{len(chosen)}/{len(CATEGORY_LABELS)}` categories enabled",
            inline=False,
        )
        return embed

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.guild_id != self.guild_id or not can_manage_reddit(interaction):
            await interaction.response.send_message("Доступ запрещён.", ephemeral=True)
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
                    "Источник больше не существует.", ephemeral=True
                )
                return
            feed.filter_categories_json = json.dumps(sorted(self.pending or set()))
            session.add(feed)
            await session.commit()
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "Эта панель доступна только на сервере.", ephemeral=True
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
                "Эта панель доступна только на сервере.", ephemeral=True
            )
            return
        dashboard = RedditDashboardView(self.bot, self.guild_id, self.owner_id, "filters")
        feeds = await _get_feeds(self.guild_id)
        snapshot = await asyncio.to_thread(_read_parser_snapshot, self.guild_id)
        await interaction.response.edit_message(
            embed=_dashboard_embed("filters", guild, self.bot, feeds, snapshot),
            view=dashboard,
        )


class TestClassificationModal(discord.ui.Modal, title="Test Reddit classification"):
    title_input = discord.ui.TextInput(
        label="Post title",
        placeholder="Official update: new character and balance changes",
        max_length=512,
    )
    summary_input = discord.ui.TextInput(
        label="Post text / summary",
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
            await interaction.response.send_message("Доступ запрещён.", ephemeral=True)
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
        embed.add_field(
            name="Test result",
            value=(
                f"**{'ACCEPT' if result.relevant else 'REJECT'}**\n"
                f"Priority: {priority_for_categories(result.categories)}\n"
                f"Categories: {', '.join(sorted(result.categories))}\n"
                f"Reason: {result.reason[:700]}"
            ),
            inline=False,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)


class RedditCommandsCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(name="reddit", description="Open the Jersey Reddit control center")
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

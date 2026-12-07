from __future__ import annotations

from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import discord

if TYPE_CHECKING:
    from discord.ext.commands import Bot

JERSEY_RED = 0xC41E3A
JERSEY_WARNING = 0xD97706
JERSEY_ERROR = 0xDC2626
JERSEY_INFO = 0x1F2937
NEWS_FOOTER = "Jersey • News"
SYSTEMS_FOOTER = "Jersey • Systems"


def _resolve_embed_color(
    title: str | None,
    description: str | None,
    color: int | None,
) -> int:
    """Choose a Phoenix Signal status color unless a caller explicitly overrides it."""
    if color is not None:
        return color
    text = f"{title or ''} {description or ''}".casefold()
    if any(
        marker in text
        for marker in (
            "❌",
            "⛔",
            "ошибка",
            "не удалось",
            "отказано",
            "недостаточно прав",
            "доступ запрещён",
        )
    ):
        return JERSEY_ERROR
    if any(
        marker in text
        for marker in ("⚠️", "предупреждение", "требуется внимание", "проверьте", "некоррект")
    ):
        return JERSEY_WARNING
    if any(marker in text for marker in ("ℹ️", "информация", "статус", "диагностика")):
        return JERSEY_INFO
    return JERSEY_RED


def create_embed(
    title: str | None,
    description: str | None = None,
    guild: discord.Guild | None = None,
    color: int | None = None,
    url: str | None = None,
    *,
    bot: Bot | None = None,
    footer_text: str = SYSTEMS_FOOTER,
    thumbnail_url: str | None = None,
    include_bot_thumbnail: bool = False,
) -> discord.Embed:
    """Create a consistently branded Jersey embed using live Discord assets."""
    embed = discord.Embed(
        title=title,
        description=description,
        color=_resolve_embed_color(title, description, color),
        url=url,
    )
    guild_icon = guild.icon.url if guild and guild.icon else None
    if guild is not None:
        embed.set_author(name=guild.name, icon_url=guild_icon)
    bot_avatar = bot.user.display_avatar.url if bot is not None and bot.user is not None else None
    if thumbnail_url:
        embed.set_thumbnail(url=thumbnail_url)
    elif include_bot_thumbnail and bot_avatar:
        embed.set_thumbnail(url=bot_avatar)
    # News publishers may append their source identity; ordinary command footers stay fixed.
    resolved_footer = (
        footer_text
        if footer_text == NEWS_FOOTER or footer_text.startswith(f"{NEWS_FOOTER} ")
        else SYSTEMS_FOOTER
    )
    embed.set_footer(text=resolved_footer, icon_url=guild_icon)
    return embed


async def send_embed(
    interaction: discord.Interaction,
    bot: Bot,
    description: str,
    *,
    title: str | None = None,
    ephemeral: bool = True,
) -> None:
    """Send textual slash-command output as a branded Jersey embed."""
    clean_description = description[:4096]
    if title is None:
        lowered = clean_description.casefold()
        if clean_description.startswith(("❌", "⛔")) or any(
            marker in lowered
            for marker in ("ошибка", "не удалось", "отказано", "недостаточно прав")
        ):
            title = "Операция не выполнена"
        elif clean_description.startswith("⚠️") or any(
            marker in lowered for marker in ("требуется внимание", "некоррект", "проверьте")
        ):
            title = "Требуется внимание"
        elif clean_description.startswith("✅"):
            title = "Готово"
        else:
            title = "Информация"
    embed = create_embed(
        title=title,
        description=clean_description,
        guild=interaction.guild,
        bot=bot,
    )
    if interaction.response.is_done():
        await interaction.followup.send(embed=embed, ephemeral=ephemeral)
    else:
        await interaction.response.send_message(embed=embed, ephemeral=ephemeral)


_GAME_THUMBNAILS = {
    "dota2": "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/570/header.jpg",
    "wutheringwaves": "https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/3513350/e8eba9795ee09675873ba60232a7ddcc4f222ad9/header.jpg?t=1794439536",
    "wutheringwavesleaks": "https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/3513350/e8eba9795ee09675873ba60232a7ddcc4f222ad9/header.jpg?t=1794439536",
    "deadlockthegame": "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/1422450/header.jpg",
}


def _game_thumbnail(subreddit: str) -> str | None:
    """Resolve game artwork regardless of Reddit's r/ prefix or casing."""
    key = "".join(character for character in subreddit.casefold() if character.isalnum())
    if key.startswith("r") and key[1:] in _GAME_THUMBNAILS:
        key = key[1:]
    return _GAME_THUMBNAILS.get(key)


def _format_reddit_published(value: object) -> str | None:
    """Format RSS dates compactly and consistently instead of exposing raw ISO text."""
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    try:
        published = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        try:
            published = parsedate_to_datetime(raw)
        except (TypeError, ValueError, OverflowError):
            return raw[:40]
    if published.tzinfo is None:
        published = published.replace(tzinfo=UTC)
    published = published.astimezone(UTC)
    return published.strftime("%d.%m.%Y • %H:%M UTC")


def _valid_http_url(value: object) -> str | None:
    """Return a Discord-safe absolute HTTP(S) URL, or None for malformed input."""
    if not isinstance(value, str):
        return None
    candidate = value.strip()
    if not candidate or any(character.isspace() for character in candidate):
        return None
    try:
        parsed = urlsplit(candidate)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return None
        # Accessing .port validates malformed port numbers.
        _ = parsed.port
    except ValueError:
        return None
    return candidate


def create_game_news_embed(
    article: dict[str, object],
    game: str,
    guild: discord.Guild | None,
    bot: Bot | None = None,
) -> discord.Embed:
    """Render normalized official game news using Jersey's established news visual style."""
    title = str(article.get("title") or "Официальная новость")[:256]
    content = str(article.get("content") or "").strip()
    if len(content) > 4096:
        content = content[:4093].rsplit(" ", 1)[0] + "…"
    embed = create_embed(
        title=title,
        description=content or "В оригинальной публикации доступны подробности.",
        guild=guild,
        url=_valid_http_url(article.get("url")),
        bot=bot,
        footer_text=f"{NEWS_FOOTER} {game}",
    )
    provider = str(article.get("provider") or "steam").casefold()
    provider_label = "Epic Games" if provider == "epic" else "Steam News"
    embed.set_author(name=f"{game[:80]} • {provider_label}")
    # Only article-specific media belongs in a news hero. A game library
    # capsule is not a safe substitute for a missing announcement image.
    image_url = _valid_http_url(article.get("image_url"))
    if image_url:
        embed.set_image(url=image_url)
    published_at = article.get("published_at")
    if isinstance(published_at, int) and published_at > 0:
        published = datetime.fromtimestamp(published_at, UTC)
        embed.add_field(
            name="Дата публикации",
            value=published.strftime("%d.%m.%Y  •  %H:%M UTC"),
            inline=True,
        )
    feed_label = str(article.get("feed_label") or "Steam News")[:100]
    embed.add_field(name="Раздел", value=feed_label, inline=True)
    return embed


def create_reddit_embed(
    post: dict[str, object],
    guild: discord.Guild | None,
    bot: Bot | None = None,
) -> discord.Embed:
    """Render normalized Reddit parser output without coupling the parser to Discord."""
    title = str(post.get("title") or "Без заголовка")[:256]
    summary = str(post.get("summary") or "").strip()
    if len(summary) > 400:
        summary = summary[:397] + "..."
    subreddit = str(post.get("subreddit") or "").removeprefix("r/")
    news_footer = f"{NEWS_FOOTER} /r{subreddit}" if subreddit else NEWS_FOOTER
    embed = create_embed(
        title=title,
        description=summary or None,
        guild=guild,
        url=str(post.get("url") or "") or None,
        bot=bot,
        footer_text=news_footer,
        include_bot_thumbnail=False,
        thumbnail_url=None,
    )
    # Use the full-size game header as the Reddit embed artwork. A thumbnail
    # is easy to miss and some Discord clients render it inconsistently.
    game_image = _game_thumbnail(str(post.get("subreddit") or ""))
    if game_image:
        embed.set_image(url=game_image)
    author = str(post.get("author") or "Неизвестный").removeprefix("/u/")
    embed.set_author(
        name=f"u/{author}",
        url=f"https://reddit.com/user/{author}",
        icon_url="https://www.redditstatic.com/desktop2x/img/favicon/apple-icon-57x57.png",
    )
    image_url = post.get("image_url")
    if (
        not game_image
        and isinstance(image_url, str)
        and image_url.startswith(("https://", "http://"))
    ):
        embed.set_image(url=image_url)
    subreddit = str(post.get("subreddit") or "")
    if subreddit:
        embed.add_field(name="Сообщество", value=f"r/{subreddit}"[:1024], inline=True)
    flair = str(post.get("flair") or "").strip()
    if flair:
        embed.add_field(name="Тег (flair)", value=flair[:1024], inline=True)
    category_labels = {
        "OFFICIAL_NEWS": "Официальные новости",
        "ANNOUNCEMENT": "Анонс",
        "UPDATE": "Обновление игры",
        "PATCH_NOTES": "Патч / баланс",
        "LEAK": "Утечка",
        "DATAMINE": "Датамайн",
        "GAME_DISCOVERY": "Игровое открытие",
        "UPCOMING_CONTENT": "Будущий контент",
        "BUG_FIXES": "Баг / эксплойт",
        "KNOWN_ISSUES": "Известная проблема",
        "HOTFIX": "Хотфикс",
        "GAMEPLAY_FINDING": "Находка игрового процесса",
        "ESPORTS_NEWS": "Киберспорт",
        "ROSTER_CHANGE": "Изменение состава",
        "GUIDE": "Полезный гайд",
    }
    raw_categories = post.get("classifier_categories")
    if isinstance(raw_categories, list):
        labels = [
            category_labels[item]
            for item in raw_categories
            if isinstance(item, str) and item in category_labels
        ]
        if labels:
            embed.add_field(name="Тема", value=", ".join(labels)[:1024], inline=True)
    priority = post.get("priority")
    if isinstance(priority, str) and priority:
        priority_labels = {
            "P0": "Критический",
            "P1": "Высокий",
            "P2": "Важный",
            "P3": "Киберспорт",
            "P4": "Полезный гайд",
            "P5": "Качественный мем",
            "P6": "Обсуждение",
            "P7": "Низкая релевантность",
        }
        embed.add_field(
            name="Приоритет",
            value=f"{priority} • {priority_labels.get(priority, priority)}",
            inline=True,
        )
    published = _format_reddit_published(post.get("published"))
    if published:
        embed.add_field(name="Опубликовано", value=published, inline=True)
    return embed

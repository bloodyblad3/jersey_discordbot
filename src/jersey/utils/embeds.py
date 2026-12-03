from __future__ import annotations

from typing import TYPE_CHECKING

import discord

if TYPE_CHECKING:
    from discord.ext.commands import Bot

JERSEY_RED = 0xB30000
NEWS_FOOTER = "Jersey • News"
SYSTEMS_FOOTER = "Jersey • Systems"


def create_embed(
    title: str,
    description: str | None = None,
    guild: discord.Guild | None = None,
    color: int = JERSEY_RED,
    url: str | None = None,
    *,
    bot: Bot | None = None,
    footer_text: str = SYSTEMS_FOOTER,
) -> discord.Embed:
    """Create a consistently branded Jersey embed using live Discord assets."""
    embed = discord.Embed(title=title, description=description, color=color, url=url)
    guild_icon = guild.icon.url if guild and guild.icon else None
    if guild is not None:
        embed.set_author(name=guild.name, icon_url=guild_icon)
    bot_avatar = bot.user.display_avatar.url if bot is not None and bot.user is not None else None
    if bot_avatar:
        embed.set_thumbnail(url=bot_avatar)
    embed.set_footer(text=footer_text, icon_url=guild_icon)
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
    embed = create_embed(
        title=title,
        description=summary or None,
        guild=guild,
        url=str(post.get("url") or "") or None,
        bot=bot,
        footer_text=NEWS_FOOTER,
    )
    author = str(post.get("author") or "Неизвестный").removeprefix("/u/")
    embed.set_author(
        name=f"u/{author}",
        url=f"https://reddit.com/user/{author}",
        icon_url="https://www.redditstatic.com/desktop2x/img/favicon/apple-icon-57x57.png",
    )
    image_url = post.get("image_url")
    if isinstance(image_url, str) and image_url.startswith(("https://", "http://")):
        embed.set_image(url=image_url)
    subreddit = str(post.get("subreddit") or "reddit")
    post_id = str(post.get("post_id") or "")
    footer = NEWS_FOOTER
    if subreddit:
        footer += f" • r/{subreddit}"
    if post_id:
        footer += f" • {post_id}"
    embed.set_footer(text=footer[:2048], icon_url=guild.icon.url if guild and guild.icon else None)
    return embed

from __future__ import annotations

import discord

JERSEY_RED = 0xB30000
FOOTER_TEXT = "Jersey • News & Roles"


def create_embed(
    title: str,
    description: str | None = None,
    guild: discord.Guild | None = None,
    color: int = JERSEY_RED,
    url: str | None = None,
) -> discord.Embed:
    """Build an embed using the existing Jersey red palette and footer."""
    embed = discord.Embed(title=title, description=description, color=color, url=url)
    icon_url = guild.icon.url if guild and guild.icon else None
    embed.set_footer(text=FOOTER_TEXT, icon_url=icon_url)
    return embed


def create_reddit_embed(post: dict[str, object], guild: discord.Guild | None) -> discord.Embed:
    """Render normalized parser output as a Discord embed; parser code stays Discord-free."""
    title = str(post.get("title") or "Без заголовка")[:256]
    summary = str(post.get("summary") or "").strip()
    if len(summary) > 400:
        summary = summary[:397] + "..."
    embed = create_embed(
        title=title,
        description=summary or None,
        guild=guild,
        url=str(post.get("url") or "") or None,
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
    embed.set_footer(text=f"{FOOTER_TEXT} • r/{subreddit} • {post_id}"[:2048])
    return embed

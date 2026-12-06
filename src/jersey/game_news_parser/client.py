from __future__ import annotations

import asyncio
import html
import logging
import re
from html.parser import HTMLParser
from typing import Any

import aiohttp

log = logging.getLogger(__name__)
STEAM_NEWS_URL = "https://api.steampowered.com/ISteamNews/GetNewsForApp/v2/"


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"p", "br", "div", "li", "h1", "h2", "h3", "tr"}:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"p", "div", "li", "h1", "h2", "h3", "tr"}:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def clean_steam_content(value: object, limit: int = 3500) -> str:
    raw = str(value or "")
    # Steam announcements may contain HTML and Steam BBCode-like formatting.
    raw = re.sub(
        r"\[(?:/?(?:h[1-6]|b|i|u|list|olist|\*|quote|code|hr|previewyoutube)[^]]*)\]",
        "\n",
        raw,
        flags=re.I,
    )
    parser = _TextExtractor()
    try:
        parser.feed(raw)
        text = "".join(parser.parts)
    except Exception:
        text = html.unescape(re.sub(r"<[^>]+>", " ", raw))
    text = html.unescape(text).replace("\r", "")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    compact: list[str] = []
    for line in lines:
        if line and (not compact or compact[-1]):
            compact.append(line)
        elif compact and compact[-1]:
            compact.append("")
    result = "\n".join(compact).strip()
    if len(result) > limit:
        result = result[: limit - 1].rsplit(" ", 1)[0].rstrip() + "…"
    return result


async def fetch_steam_news(
    session: aiohttp.ClientSession,
    app_id: int,
    *,
    count: int = 100,
) -> list[dict[str, Any]]:
    params = {"appid": app_id, "count": count, "maxlength": 0}
    async with session.get(STEAM_NEWS_URL, params=params) as response:
        response.raise_for_status()
        payload = await response.json(content_type=None)
    appnews = payload.get("appnews", {}) if isinstance(payload, dict) else {}
    items = appnews.get("newsitems", []) if isinstance(appnews, dict) else []
    if not isinstance(items, list):
        return []
    result: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        news_id = str(item.get("gid") or "").strip()
        url = str(item.get("url") or "").strip()
        title = str(item.get("title") or "").strip()
        if not news_id or not url.startswith("https://") or not title:
            continue
        try:
            published_at = int(item.get("date") or 0)
        except (TypeError, ValueError):
            published_at = 0
        result.append(
            {
                "id": news_id,
                "app_id": app_id,
                "title": title[:256],
                "url": url,
                "content": clean_steam_content(item.get("contents")),
                "author": str(item.get("author") or "Steam"),
                "published_at": published_at,
                "feed_label": str(item.get("feedlabel") or item.get("feedname") or "News"),
            }
        )
    return result


async def fetch_sources(sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    app_ids = sorted(
        {
            int(source["app_id"])
            for source in sources
            if str(source.get("provider", "steam")) == "steam"
            and int(source.get("app_id", 0)) > 0
        }
    )
    timeout = aiohttp.ClientTimeout(total=35, connect=10)
    connector = aiohttp.TCPConnector(limit=5, ttl_dns_cache=300)
    async with aiohttp.ClientSession(timeout=timeout, connector=connector) as session:
        results = await asyncio.gather(
            *(fetch_steam_news(session, app_id) for app_id in app_ids),
            return_exceptions=True,
        )
    articles: list[dict[str, Any]] = []
    for app_id, result in zip(app_ids, results, strict=True):
        if isinstance(result, asyncio.CancelledError):
            raise result
        if isinstance(result, BaseException):
            log.warning("Steam news fetch failed for app_id=%s: %s", app_id, result)
            continue
        articles.extend(result)
    return articles

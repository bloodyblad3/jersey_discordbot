from __future__ import annotations

import asyncio
import html
import logging
import re
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlsplit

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


def _valid_http_url(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    candidate = html.unescape(value).strip()
    if not candidate or any(character.isspace() for character in candidate):
        return None
    try:
        parsed = urlsplit(candidate)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return None
        _ = parsed.port
    except ValueError:
        return None
    return candidate


def _resolve_steam_image(value: str, clan_id: object = None) -> str | None:
    image = html.unescape(value).strip().strip("\"'")
    for macro in ("{STEAM_CLAN_LOC_IMAGE}", "{STEAM_CLAN_IMAGE}"):
        if image.startswith(macro):
            path = image.split("}", 1)[1].lstrip("/")
            if not path:
                return None
            first_segment = path.split("/", 1)[0]
            if not first_segment.isdigit():
                clan_id_text = str(clan_id or "")
                if not clan_id_text.isdigit():
                    return None
                path = f"{int(clan_id_text)}/{path}"
            image = f"https://clan.akamai.steamstatic.com/images/{path}"
            break
    if image.startswith("//"):
        image = f"https:{image}"
    return _valid_http_url(image)


def extract_steam_image(value: object, clan_id: object = None) -> str | None:
    """Extract a Steam announcement's hero image from HTML, Markdown or BBCode."""
    raw = html.unescape(str(value or ""))
    raw = html.unescape(raw)

    patterns = (
        # Steam BBCode: [img]URL[/img], [img src="URL"], [img=URL]
        r"\[img\b[^\]]*\bsrc\s*=\s*[\"']?([^\"'\]\s]+)",
        r"\[img\s*=\s*[\"']?([^\"'\]\s]+)",
        r"\[img\s+([^]\s]+)[^\]]*\]",
        r"\[img\]\s*(.*?)\s*\[/img\]",
        # Markdown image: ![alt](URL)
        r"!\[[^\]]*\]\(\s*<?([^)\s>]+)>?(?:\s+[\"'][^)]*[\"'])?\s*\)",
        # HTML image, including unquoted src attributes
        r"<img\b[^>]*?\bsrc\s*=\s*(?:[\"']([^\"']+)[\"']|([^\s>]+))",
        # Plain Steam CDN image URLs sometimes appear in the body without markup.
        r"(https?://[^\s\]\"'<>]+\.(?:png|jpe?g|webp|gif)(?:\?[^\s\]\"'<>]*)?)",
    )
    for pattern in patterns:
        match = re.search(pattern, raw, flags=re.I | re.S)
        if not match:
            continue
        candidate = next((group for group in match.groups() if group), "")
        image = _resolve_steam_image(candidate, clan_id)
        if image:
            return image
    return None


def clean_steam_content(value: object, limit: int = 3000) -> str:
    """Convert Steam HTML/BBCode into readable Discord Markdown."""
    raw = html.unescape(str(value or ""))
    # Drop images and video embeds; images are rendered separately on the Embed.
    raw = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", raw)
    raw = re.sub(r"\[img\b[^\]]*\].*?(?:\[/img\]|(?=\[))", "", raw, flags=re.I | re.S)
    raw = re.sub(r"<img\b[^>]*>", "", raw, flags=re.I | re.S)
    raw = re.sub(r"\[previewyoutube\b[^\]]*\].*?\[/previewyoutube\]", "", raw, flags=re.I | re.S)

    # Convert links before stripping generic BBCode tags.
    raw = re.sub(
        r"\[url\s*=\s*[\"']?([^\]\s\"']+)[\"']?\s*\](.*?)\[/url\]",
        lambda m: f"{m.group(2).strip()} ({m.group(1).strip()})",
        raw,
        flags=re.I | re.S,
    )
    raw = re.sub(
        r"\[url\](.*?)\[/url\]",
        lambda m: m.group(1).strip(),
        raw,
        flags=re.I | re.S,
    )

    # Steam uses both HTML and BBCode. Handle structural tags first so
    # paragraphs, lists and tables remain readable instead of leaking tokens.
    raw = re.sub(r"\[(?:/?p|/?div|/?h[1-6])\]", "\n", raw, flags=re.I)
    raw = re.sub(r"\[/?(?:table|tbody|thead)\b[^\]]*\]", "\n", raw, flags=re.I)
    raw = re.sub(r"\[/?tr\b[^\]]*\]", "\n", raw, flags=re.I)
    raw = re.sub(r"\[/?t[dh]\b[^\]]*\]", "  |  ", raw, flags=re.I)
    raw = re.sub(r"\[/?li\b[^\]]*\]", "\n• ", raw, flags=re.I)
    raw = re.sub(r"\[/?(?:list|olist|quote|hr)\b[^\]]*\]", "\n", raw, flags=re.I)
    raw = raw.replace("[*]", "\n• ")

    # Inline formatting.
    raw = re.sub(r"\[b\](.*?)\[/b\]", r"**\1**", raw, flags=re.I | re.S)
    raw = re.sub(r"\[i\](.*?)\[/i\]", r"*\1*", raw, flags=re.I | re.S)
    raw = re.sub(r"\[u\](.*?)\[/u\]", r"__\1__", raw, flags=re.I | re.S)
    raw = re.sub(r"\[/?(?:code|strike|spoiler)\]", "", raw, flags=re.I)

    # Remove any remaining well-formed BBCode tags, including tags with attributes.
    raw = re.sub(r"\[[^\]]+\]", " ", raw)

    parser = _TextExtractor()
    try:
        parser.feed(raw)
        text = "".join(parser.parts)
    except Exception:
        text = html.unescape(re.sub(r"<[^>]+>", " ", raw))
    text = html.unescape(text).replace("\r", "").replace("\xa0", " ")
    lines = [re.sub(r"[ \t]+", " ", line).strip(" |") for line in text.splitlines()]
    result = "\n".join(line for line in lines if line).strip()
    result = re.sub(r"\n{3,}", "\n\n", result)
    if len(result) > limit:
        result = result[: limit - 1].rsplit(" ", 1)[0].rstrip() + "…"
    return result


class _MetaImageExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.image: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.casefold() != "meta" or self.image:
            return
        values = {key.casefold(): value for key, value in attrs if value}
        property_name = (values.get("property") or values.get("name") or "").casefold()
        if property_name in {"og:image", "og:image:url", "twitter:image"}:
            self.image = values.get("content")


def extract_page_image(document: object) -> str | None:
    """Extract a public preview image from a Steam announcement page."""
    parser = _MetaImageExtractor()
    try:
        parser.feed(str(document or ""))
    except Exception:
        return None
    return _valid_http_url(parser.image)


async def _fetch_page_image(session: aiohttp.ClientSession, url: str) -> str | None:
    try:
        async with session.get(url, allow_redirects=True) as response:
            if response.status != 200:
                return None
            document = await response.text(errors="replace")
        return extract_page_image(document)
    except (TimeoutError, aiohttp.ClientError, ValueError):
        log.debug("Could not fetch Steam announcement preview image: %s", url)
        return None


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
        try:
            parsed_url = urlsplit(url)
            valid_url = (
                parsed_url.scheme in {"http", "https"}
                and bool(parsed_url.hostname)
                and not any(character.isspace() for character in url)
            )
            _ = parsed_url.port
        except ValueError:
            valid_url = False
        if not news_id or not valid_url or not title:
            log.warning(
                "Skipping Steam news item with invalid URL: app_id=%s news_id=%s url=%r",
                app_id,
                news_id,
                url[:200],
            )
            continue
        try:
            published_at = int(item.get("date") or 0)
        except (TypeError, ValueError):
            published_at = 0
        image_url = extract_steam_image(item.get("contents"), item.get("clanid"))
        if not image_url:
            image_url = _resolve_steam_image(str(item.get("preview") or ""), item.get("clanid"))
        if image_url:
            log.debug("Steam news image found: app_id=%s news_id=%s", app_id, news_id)
        else:
            log.debug(
                "Steam news has no image in API payload: app_id=%s news_id=%s", app_id, news_id
            )
        result.append(
            {
                "id": news_id,
                "app_id": app_id,
                "title": title[:256],
                "url": url,
                "content": clean_steam_content(item.get("contents")),
                "image_url": image_url,
                "author": str(item.get("author") or "Steam"),
                "published_at": published_at,
                "feed_label": str(item.get("feedlabel") or item.get("feedname") or "News"),
            }
        )
    missing_previews = [article for article in result[:20] if not article.get("image_url")]
    if missing_previews:
        semaphore = asyncio.Semaphore(4)

        async def fill_preview(article: dict[str, Any]) -> None:
            async with semaphore:
                image_url = await _fetch_page_image(session, str(article["url"]))
            if image_url:
                article["image_url"] = image_url
                log.debug(
                    "Steam announcement preview recovered from page metadata: app_id=%s news_id=%s",
                    article["app_id"],
                    article["id"],
                )

        await asyncio.gather(*(fill_preview(article) for article in missing_previews))
    return result


async def fetch_sources(sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    app_ids = sorted(
        {
            int(source["app_id"])
            for source in sources
            if str(source.get("provider", "steam")) == "steam" and int(source.get("app_id", 0)) > 0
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
            raise RuntimeError(f"Steam news fetch failed for app_id={app_id}") from result
        articles.extend(result)
    return articles

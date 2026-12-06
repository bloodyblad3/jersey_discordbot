from __future__ import annotations

import asyncio
import html
import logging
import os
import re
import feedparser
from html.parser import HTMLParser
from typing import Any
from urllib.parse import quote, urljoin, urlsplit

import aiohttp

log = logging.getLogger(__name__)
STEAM_NEWS_URL = "https://api.steampowered.com/ISteamNews/GetNewsForApp/v2/"
EPIC_NEWS_URL = "https://www.fortnite.com/news.data"
DEFAULT_EPIC_RSS_URL = "https://fortnitenews.com/rss/"
DEFAULT_EPIC_LOCALE = "en-US"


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


def _normalize_steam_news_url(value: object) -> str | None:
    """Validate a Steam URL while safely encoding literal spaces."""
    if not isinstance(value, str):
        return None
    candidate = html.unescape(value).strip()
    if not candidate:
        return None
    candidate = quote(candidate, safe=":/?#[]@!&()*+,;=%")
    try:
        parsed = urlsplit(candidate)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return None
        _ = parsed.port
    except ValueError:
        return None
    return candidate


def _valid_http_url(value: object) -> str | None:
'()*+,;=%")
    try:
        parsed = urlsplit(candidate)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return None
        _ = parsed.port
    except ValueError:
        return None
    return candidate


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
        normalized_url = _normalize_steam_news_url(url)
        if not news_id or normalized_url is None or not title:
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
        image_url = None
        # Prefer article-specific assets; never substitute a generic game header.
        for candidate in (
            item.get("header_image"),
            item.get("preview"),
            item.get("image"),
            item.get("feedimage"),
            item.get("feed_image"),
        ):
            image_url = _resolve_steam_image(str(candidate or ""), item.get("clanid"))
            if image_url:
                break
        if not image_url:
            image_url = extract_steam_image(item.get("contents"), item.get("clanid"))
        if image_url:
            log.debug("Steam news image found: app_id=%s news_id=%s", app_id, news_id)
        else:
            log.debug(
                "Steam news has no image in API payload: app_id=%s news_id=%s", app_id, news_id
            )
        result.append(
            {
                "id": news_id,
                "provider": "steam",
                "app_id": app_id,
                "title": title[:256],
                "url": normalized_url,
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


def _first_text(item: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _epic_timestamp(value: object) -> int:
    if isinstance(value, (int, float)):
        return int(value / 1000) if value > 10_000_000_000 else int(value)
    if isinstance(value, str) and value.strip():
        from datetime import UTC, datetime
        from email.utils import parsedate_to_datetime

        raw = value.strip()
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            try:
                parsed = parsedate_to_datetime(raw)
            except (TypeError, ValueError, OverflowError):
                return 0
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return int(parsed.timestamp())
    return 0


def _epic_image(item: dict[str, Any]) -> str | None:
    for key in (
        "shareImage",
        "image",
        "imageUrl",
        "imgSrc",
        "thumbnail",
        "featuredImage",
        "heroImage",
    ):
        value = item.get(key)
        if isinstance(value, dict):
            value = value.get("url") or value.get("src")
        if isinstance(value, str):
            image = _valid_http_url(urljoin("https://www.fortnite.com/", value))
            if image:
                return image
    return None


def _epic_content(item: dict[str, Any]) -> str:
    value = _first_text(item, "description", "excerpt", "summary", "body")
    return clean_steam_content(value, limit=3000) if value else ""


def normalize_epic_post(
    item: dict[str, Any], locale: str = DEFAULT_EPIC_LOCALE
) -> dict[str, Any] | None:
    """Normalize an Epic Fortnite blog item to the common Game News contract."""
    title = _first_text(item, "title", "headline", "heading")
    slug = _first_text(item, "slug", "id", "urlPattern", "link", "url")
    if not title or not slug:
        return None
    raw_url = _first_text(item, "url", "link", "articleUrl", "urlPattern")
    if raw_url.startswith("/"):
        raw_url = f"https://www.fortnite.com{raw_url}"
    url = _valid_http_url(raw_url)
    if not url:
        slug_path = slug.lstrip("/")
        if not slug_path.startswith("news/"):
            slug_path = f"news/{slug_path}"
        url = f"https://www.fortnite.com/{slug_path}"
    published_at = _epic_timestamp(
        item.get("date")
        or item.get("publishedAt")
        or item.get("publishedDate")
        or item.get("createdAt")
    )
    category_value = item.get("categories") or item.get("category") or item.get("tags") or []
    if isinstance(category_value, list):
        category = ", ".join(
            str(entry.get("name") or entry.get("title") or entry.get("label") or "")
            if isinstance(entry, dict)
            else str(entry)
            for entry in category_value
        )
    elif isinstance(category_value, dict):
        category = str(category_value.get("name") or category_value.get("title") or "")
    else:
        category = str(category_value or "")
    article_id = slug.strip("/").casefold()
    if article_id.startswith("news/"):
        article_id = article_id.removeprefix("news/")
    return {
        "id": f"epic:{article_id}",
        "provider": "epic",
        "app_id": 0,
        "title": title[:256],
        "url": url,
        "content": _epic_content(item),
        "image_url": _epic_image(item),
        "author": "Epic Games",
        "published_at": published_at,
        "feed_label": category[:100] or "Fortnite News",
        "locale": locale,
    }


def _decode_fortnite_data(payload: object) -> object:
    """Decode Fortnite's indexed SvelteKit page-data payload."""
    if not isinstance(payload, list):
        raise ValueError("Fortnite page-data response is not an indexed array")
    values = payload

    def resolve(index: object, depth: int = 0) -> object:
        if depth > 100 or not isinstance(index, int) or isinstance(index, bool):
            raise ValueError("Fortnite page-data contains an invalid reference")
        if index < 0:
            return None
        if index >= len(values):
            raise ValueError("Fortnite page-data contains an out-of-range reference")
        value = values[index]
        if isinstance(value, list):
            return [resolve(entry, depth + 1) for entry in value]
        if isinstance(value, dict):
            decoded: dict[str, object] = {}
            for key, child_index in value.items():
                if not isinstance(key, str) or not key.startswith("_") or not key[1:].isdigit():
                    raise ValueError("Fortnite page-data contains an invalid object key")
                key_index = int(key[1:])
                if key_index >= len(values) or not isinstance(values[key_index], str):
                    raise ValueError("Fortnite page-data contains an invalid object key reference")
                decoded[values[key_index]] = resolve(child_index, depth + 1)
            return decoded
        return value

    return resolve(0)


def _parse_epic_rss(payload: bytes | str, locale: str, count: int) -> list[dict[str, Any]]:
    """Normalize a Fortnite RSS feed into the shared Game News contract."""
    parsed = feedparser.parse(payload)
    articles: list[dict[str, Any]] = []
    for item in parsed.entries[: max(0, count)]:
        link = _first_text(item, "link")
        if not link:
            for candidate in item.get("links", []):
                if candidate.get("rel") in {None, "alternate"}:
                    link = str(candidate.get("href") or "").strip()
                    if link:
                        break
        if not link:
            continue

        image_url = None
        for collection_name in ("enclosures", "media_content", "media_thumbnail"):
            for media in item.get(collection_name, []):
                image_url = _valid_http_url(media.get("href") or media.get("url"))
                if image_url:
                    break
            if image_url:
                break

        content_entries = item.get("content", [])
        description = _first_text(item, "summary", "description")
        if not description and content_entries:
            description = str(content_entries[0].get("value") or "").strip()
        if not image_url:
            image_url = extract_steam_image(description)

        tags = [
            {"label": str(tag.get("term") or tag.get("label") or "").strip()}
            for tag in item.get("tags", [])
            if str(tag.get("term") or tag.get("label") or "").strip()
        ]
        path = urlsplit(link).path
        post = {
            "title": _first_text(item, "title"),
            "slug": path,
            "link": link,
            "url": link,
            "description": description,
            "publishedDate": _first_text(item, "published", "updated", "created"),
            "tags": tags,
            "imgSrc": image_url,
        }
        article = normalize_epic_post(post, locale)
        if article is None:
            continue
        guid = _first_text(item, "id", "guid")
        if guid:
            article["id"] = f"epic:{guid}"
        articles.append(article)
    return articles


async def _fetch_epic_rss(
    session: aiohttp.ClientSession,
    *,
    locale: str,
    count: int,
) -> list[dict[str, Any]]:
    configured_url = os.getenv("FORTNITE_NEWS_RSS_URL", "").strip()
    feed_url = (
        configured_url.replace("{locale}", locale)
        if configured_url
        else DEFAULT_EPIC_RSS_URL.format(locale=locale)
    )
    headers = {
        "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml",
        "User-Agent": "JerseyGameNews/1.0 (+https://github.com/bloodyblad3/jersey_discordbot)",
    }
    async with session.get(feed_url, headers=headers) as response:
        response.raise_for_status()
        payload = await response.text(errors="replace")
    articles = _parse_epic_rss(payload, locale, count)
    if not articles:
        raise ValueError("Fortnite RSS fallback returned no parseable articles")
    log.info("Fortnite RSS fallback fetched: locale=%s articles=%d", locale, len(articles))
    return articles


async def fetch_epic_news(
    session: aiohttp.ClientSession,
    *,
    locale: str = DEFAULT_EPIC_LOCALE,
    count: int = 50,
) -> list[dict[str, Any]]:
    """Fetch Fortnite's public news listing through its page-data endpoint.

    The former /fortnite/api/blog/getPosts endpoint is blocked with HTTP 403
    for ordinary server-side clients. The public /news.data route is the same
    data source used by the Fortnite News website.
    """
    params = {"lang": locale}
    headers = {
        "Accept": "application/json",
        "Referer": f"https://www.fortnite.com/news?lang={locale}",
        "User-Agent": (
            "Mozilla/5.0 (compatible; JerseyGameNews/1.0; "
            "+https://github.com/bloodyblad3/jersey_discordbot)"
        ),
    }
    try:
        async with session.get(EPIC_NEWS_URL, params=params, headers=headers) as response:
            response.raise_for_status()
            payload = await response.json(content_type=None)
        decoded = _decode_fortnite_data(payload)
    except (aiohttp.ClientError, TimeoutError, ValueError) as error:
        log.warning(
            "Fortnite website endpoint unavailable (%s); trying RSS fallback",
            error,
        )
        return await _fetch_epic_rss(session, locale=locale, count=count)
    if not isinstance(decoded, dict):
        raise ValueError("Fortnite page-data root is not an object")
    route = decoded.get("routes/news._index")
    if not isinstance(route, dict):
        raise ValueError("Fortnite page-data is missing the news index route")
    page = route.get("data")
    if not isinstance(page, dict):
        raise ValueError("Fortnite page-data is missing the news index payload")

    listing: list[dict[str, Any]] = []
    hero = page.get("heroNewsItem")
    if isinstance(hero, dict):
        listing.append(hero)
    recent = page.get("recentNewsItems")
    if isinstance(recent, dict):
        items = recent.get("newsItems")
        if isinstance(items, list):
            listing.extend(item for item in items if isinstance(item, dict))

    # Keep the site's own ordering (featured item first), and avoid duplicate
    # article links that can occur between the hero and recent-news collections.
    articles: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in listing:
        link = _first_text(item, "link", "url")
        if not link:
            continue
        article = normalize_epic_post(item, locale)
        if article is None or article["url"] in seen:
            continue
        seen.add(article["url"])
        articles.append(article)
        if len(articles) >= count:
            break

    log.info("Epic Games news fetched: locale=%s articles=%d", locale, len(articles))
    return articles


async def fetch_sources(sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Fetch providers independently; one provider failure never blocks another."""
    steam_ids = sorted(
        {
            int(source["app_id"])
            for source in sources
            if str(source.get("provider", "steam")).casefold() == "steam"
            and int(source.get("app_id", 0)) > 0
        }
    )
    epic_enabled = any(str(source.get("provider", "")).casefold() == "epic" for source in sources)
    epic_locale = os.getenv("FORTNITE_NEWS_LOCALE", DEFAULT_EPIC_LOCALE).strip()
    if not epic_locale or len(epic_locale) > 16:
        epic_locale = DEFAULT_EPIC_LOCALE
    timeout = aiohttp.ClientTimeout(total=35, connect=10)
    connector = aiohttp.TCPConnector(limit=8, ttl_dns_cache=300)
    async with aiohttp.ClientSession(timeout=timeout, connector=connector) as session:
        jobs: list[tuple[str, Any]] = [
            (f"steam:{app_id}", fetch_steam_news(session, app_id)) for app_id in steam_ids
        ]
        if epic_enabled:
            jobs.append(("epic:fortnite", fetch_epic_news(session, locale=epic_locale)))
        results = await asyncio.gather(
            *(job for _, job in jobs),
            return_exceptions=True,
        )
    articles: list[dict[str, Any]] = []
    for (source_name, _), result in zip(jobs, results, strict=True):
        if isinstance(result, asyncio.CancelledError):
            raise result
        if isinstance(result, BaseException):
            log.error("Game News provider failed independently: %s: %s", source_name, result)
            continue
        articles.extend(result)
    return articles

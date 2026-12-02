from __future__ import annotations

import asyncio
import html
import logging
import re
from dataclasses import asdict, dataclass
from typing import Any

import aiohttp
import feedparser

log = logging.getLogger(__name__)
_TAG_RE = re.compile(r"<[^>]*>")
_IMAGE_RE = re.compile(r'<img[^>]+src=["\']([^"\']+)["\']', re.IGNORECASE)


class RSSParseError(ValueError):
    """Raised when an RSS/Atom response cannot be parsed into entries."""


class RSSFetchError(RuntimeError):
    """Raised after an RSS endpoint failed all retry attempts."""


@dataclass(frozen=True, slots=True)
class FeedEntry:
    id: str
    title: str
    url: str
    summary: str
    author: str
    published: str | None
    image_url: str | None
    categories: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["categories"] = list(self.categories)
        return data


def _plain_text(value: object) -> str:
    text = html.unescape(_TAG_RE.sub(" ", str(value or "")))
    return " ".join(text.split())


def _entry_image(entry: Any, raw_summary: str) -> str | None:
    for media_key in ("media_thumbnail", "media_content"):
        media = entry.get(media_key, [])
        if media and isinstance(media, list):
            candidate = media[0].get("url")
            if isinstance(candidate, str):
                return candidate
    match = _IMAGE_RE.search(raw_summary)
    return match.group(1) if match else None


def parse_feed(payload: str | bytes, source_url: str = "") -> list[FeedEntry]:
    """Parse RSS or Atom into a stable, transport-independent representation."""
    parsed = feedparser.parse(payload)
    if getattr(parsed, "bozo", False) and not parsed.entries:
        reason = type(getattr(parsed, "bozo_exception", None)).__name__
        raise RSSParseError(f"Malformed RSS/Atom document ({reason})")
    entries: list[FeedEntry] = []
    for raw in parsed.entries:
        link = str(raw.get("link") or source_url)
        raw_summary = str(raw.get("summary") or "")
        raw_content = raw.get("content") or []
        if not raw_summary and raw_content:
            raw_summary = str(raw_content[0].get("value") or "")
        categories = tuple(
            str(item.get("term")).strip()
            for item in raw.get("tags", [])
            if item.get("term")
        )
        entry_id = str(raw.get("id") or raw.get("guid") or link).strip()
        if not entry_id:
            continue
        title = _plain_text(raw.get("title") or "Без заголовка")[:512]
        entries.append(
            FeedEntry(
                id=entry_id,
                title=title,
                url=link,
                summary=_plain_text(raw_summary),
                author=str(raw.get("author") or "Неизвестный"),
                published=str(raw.get("published") or raw.get("updated") or "") or None,
                image_url=_entry_image(raw, raw_summary),
                categories=categories,
            )
        )
    return entries


@dataclass(frozen=True, slots=True)
class HTTPFeedResponse:
    status: int
    body: bytes
    etag: str | None
    last_modified: str | None


async def fetch_feed(
    session: aiohttp.ClientSession,
    url: str,
    *,
    etag: str | None = None,
    last_modified: str | None = None,
    semaphore: asyncio.Semaphore | None = None,
    retries: int = 3,
) -> HTTPFeedResponse:
    """Fetch a feed with conditional headers, bounded retries and exponential backoff."""
    headers = {
        "User-Agent": "JerseyDiscordBot/1.0 (+https://github.com/bloodyblad3/jersey_discordbot)",
        "Accept": "application/atom+xml, application/rss+xml, application/xml, text/xml;q=0.9",
    }
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified

    for attempt in range(retries):
        try:
            if semaphore is None:
                response_context = session.get(url, headers=headers)
            else:
                response_context = _semaphore_request(semaphore, session, url, headers)
            async with response_context as response:
                if response.status == 304:
                    return HTTPFeedResponse(304, b"", response.headers.get("ETag"), response.headers.get("Last-Modified"))
                if response.status == 429 or response.status >= 500:
                    if attempt + 1 == retries:
                        raise RSSFetchError(f"Feed returned HTTP {response.status}")
                    retry_after = response.headers.get("Retry-After")
                    delay = min(float(retry_after), 30.0) if retry_after and retry_after.isdigit() else 2**attempt
                else:
                    response.raise_for_status()
                    body = await response.read()
                    return HTTPFeedResponse(
                        response.status,
                        body,
                        response.headers.get("ETag"),
                        response.headers.get("Last-Modified"),
                    )
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            if attempt + 1 == retries:
                raise RSSFetchError(f"Feed request failed ({type(exc).__name__})") from exc
            delay = 2**attempt
        if attempt + 1 < retries:
            await asyncio.sleep(delay)
    raise RSSFetchError("Feed request exhausted retries")


class _semaphore_request:
    def __init__(self, semaphore: asyncio.Semaphore, session: aiohttp.ClientSession, url: str, headers: dict[str, str]):
        self.semaphore = semaphore
        self.session = session
        self.url = url
        self.headers = headers
        self.context: Any = None

    async def __aenter__(self) -> aiohttp.ClientResponse:
        await self.semaphore.acquire()
        self.context = self.session.get(self.url, headers=self.headers)
        try:
            return await self.context.__aenter__()
        except BaseException:
            self.semaphore.release()
            raise

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
        try:
            return await self.context.__aexit__(exc_type, exc, tb)
        finally:
            self.semaphore.release()


async def parse_feed_async(payload: str | bytes, source_url: str = "") -> list[FeedEntry]:
    """Keep feedparser's parsing work off the Discord event loop."""
    try:
        return await asyncio.to_thread(parse_feed, payload, source_url)
    except RSSParseError:
        raise
    except Exception as exc:
        log.exception("Unexpected RSS/Atom parsing error")
        raise RSSParseError("Could not parse RSS/Atom response") from exc

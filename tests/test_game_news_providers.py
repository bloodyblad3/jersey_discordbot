from __future__ import annotations

from typing import Any

import pytest

import jersey.parsers.game_news.client as game_news_client
from jersey.parsers.game_news.client import (
    _decode_fortnite_data,
    _epic_timestamp,
    _normalize_steam_news_url,
    _parse_epic_rss,
    extract_steam_image,
    normalize_epic_post,
)
from jersey.utils.embeds import create_game_news_embed


def test_steam_image_is_extracted_from_bbcode_contents() -> None:
    assert (
        extract_steam_image("[img]https://cdn.example.com/announcement.webp[/img]")
        == "https://cdn.example.com/announcement.webp"
    )


def test_steam_image_is_extracted_from_markdown_contents() -> None:
    assert (
        extract_steam_image("Patch preview ![preview](https://cdn.example.com/patch.png)")
        == "https://cdn.example.com/patch.png"
    )


def test_epic_post_normalizes_common_fields_and_image() -> None:
    article = normalize_epic_post(
        {
            "title": "Fortnite update",
            "slug": "fortnite-update",
            "date": "2026-12-05T12:30:00Z",
            "url": "https://www.fortnite.com/news/fortnite-update",
            "description": "<p>New content</p>",
            "shareImage": "https://cdn.example.com/fortnite.jpg",
            "categories": [{"name": "Battle Royale"}],
        }
    )

    assert article is not None
    assert article["id"] == "epic:fortnite-update"
    assert article["provider"] == "epic"
    assert article["app_id"] == 0
    assert article["title"] == "Fortnite update"
    assert article["published_at"] == 1796473800
    assert article["url"] == "https://www.fortnite.com/news/fortnite-update"
    assert article["image_url"] == "https://cdn.example.com/fortnite.jpg"
    assert article["feed_label"] == "Battle Royale"


def test_fortnite_page_data_decoder_resolves_indexed_objects() -> None:
    payload = [
        {"_1": 2},
        "title",
        "Fortnite update",
    ]

    assert _decode_fortnite_data(payload) == {"title": "Fortnite update"}


def test_epic_post_normalizes_fortnite_news_card_shape() -> None:
    article = normalize_epic_post(
        {
            "heading": "Fortnite Chapter Update",
            "link": "/news/fortnite-chapter-update",
            "imgSrc": "https://cdn.example.com/chapter.jpg",
            "publishedDate": "2026-12-05T12:30:00Z",
            "tags": [{"label": "Battle Royale"}],
        }
    )

    assert article is not None
    assert article["id"] == "epic:fortnite-chapter-update"
    assert article["title"] == "Fortnite Chapter Update"
    assert article["url"] == "https://www.fortnite.com/news/fortnite-chapter-update"
    assert article["image_url"] == "https://cdn.example.com/chapter.jpg"
    assert article["feed_label"] == "Battle Royale"
    assert article["published_at"] == 1796473800


def test_fortnite_rss_fallback_normalizes_article_and_image() -> None:
    payload = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/">
      <channel>
        <item>
          <title>Fortnite RSS update</title>
          <link>https://www.fortnite.com/news/fortnite-rss-update?lang=en-US</link>
          <guid>fortnite-rss-update</guid>
          <pubDate>Sat, 05 Dec 2026 12:30:00 GMT</pubDate>
          <category>Battle Royale</category>
          <description><![CDATA[<p>New content is coming.</p>]]></description>
          <enclosure url="https://cdn.example.com/fortnite-rss.jpg" type="image/jpeg" />
        </item>
      </channel>
    </rss>
    """

    articles = _parse_epic_rss(payload, "en-US", 50)

    assert len(articles) == 1
    assert articles[0]["id"] == "epic:fortnite-rss-update"
    assert articles[0]["title"] == "Fortnite RSS update"
    assert articles[0]["url"] == "https://www.fortnite.com/news/fortnite-rss-update?lang=en-US"
    assert articles[0]["image_url"] == "https://cdn.example.com/fortnite-rss.jpg"
    assert articles[0]["feed_label"] == "Battle Royale"
    assert articles[0]["published_at"] == 1796473800


def test_epic_post_without_image_remains_publishable() -> None:
    article = normalize_epic_post(
        {
            "title": "Fortnite update",
            "slug": "fortnite-update",
            "date": "2026-12-05T12:30:00Z",
        }
    )

    assert article is not None
    assert article["image_url"] is None


def test_epic_post_rejects_missing_identity() -> None:
    assert normalize_epic_post({"description": "No title or slug"}) is None


def test_epic_timestamp_accepts_unix_milliseconds_and_iso_dates() -> None:
    assert _epic_timestamp(1796473800000) == 1796473800
    assert _epic_timestamp("2026-12-05T12:30:00Z") == 1796473800


def test_epic_embed_uses_epic_brand_and_article_image() -> None:
    article = normalize_epic_post(
        {
            "title": "Fortnite update",
            "slug": "fortnite-update",
            "date": "2026-12-05T12:30:00Z",
            "shareImage": "https://cdn.example.com/fortnite.jpg",
        }
    )
    assert article is not None

    embed = create_game_news_embed(article, "Fortnite", None)

    assert embed.author.name == "Fortnite • Epic Games"
    assert embed.image.url == "https://cdn.example.com/fortnite.jpg"
    assert embed.footer.text == "Jersey • News • Fortnite"


def test_game_news_without_image_does_not_use_generic_game_art() -> None:
    embed = create_game_news_embed(
        {
            "id": "steam-1",
            "provider": "steam",
            "app_id": 3513350,
            "title": "Wuthering Waves update",
            "url": "https://store.steampowered.com/news/app/3513350/view/123",
            "image_url": None,
        },
        "Wuthering Waves",
        None,
    )

    assert embed.image.url is None


@pytest.mark.asyncio
async def test_provider_failure_does_not_block_other_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeSession:
        async def __aenter__(self) -> FakeSession:
            return self

        async def __aexit__(self, *_args: Any) -> None:
            return None

    monkeypatch.setattr(
        game_news_client.aiohttp,
        "ClientSession",
        lambda **_kwargs: FakeSession(),
    )
    monkeypatch.setattr(
        game_news_client.aiohttp,
        "TCPConnector",
        lambda **_kwargs: object(),
    )

    async def fail_steam(_session: Any, _app_id: int) -> list[dict[str, Any]]:
        raise RuntimeError("Steam temporarily unavailable")

    async def fetch_epic(_session: Any, *, locale: str = "en-US") -> list[dict[str, Any]]:
        return [{"id": "epic:fortnite", "provider": "epic", "app_id": 0}]

    monkeypatch.setattr(game_news_client, "fetch_steam_news", fail_steam)
    monkeypatch.setattr(game_news_client, "fetch_epic_news", fetch_epic)

    articles = await game_news_client.fetch_sources(
        [
            {"provider": "steam", "app_id": 570},
            {"provider": "epic", "app_id": 0},
        ]
    )

    assert [article["provider"] for article in articles] == ["epic"]


def test_steam_news_url_encodes_spaces_without_changing_url_structure() -> None:
    url = "https://steamstore-a.akamaihd.net/news/externalpost/PC Gamer/1823191198617027"
    assert _normalize_steam_news_url(url) == (
        "https://steamstore-a.akamaihd.net/news/externalpost/PC%20Gamer/1823191198617027"
    )


def test_steam_news_url_rejects_non_http_urls() -> None:
    assert _normalize_steam_news_url("javascript:alert(1)") is None

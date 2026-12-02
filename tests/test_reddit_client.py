from __future__ import annotations

import pytest
from unittest.mock import AsyncMock

from jersey.parsers.rss import HTTPFeedResponse, RSSFetchError
from jersey.reddit_parser import client
from jersey.reddit_parser.state import RedditStateStore


FEED = {
    "guild_id": 123,
    "subreddit": "Example",
    "channel_id": 456,
    "allowed_flairs": [],
    "last_post_id": "known-post",
}


@pytest.mark.asyncio
async def test_reddit_unavailable_is_a_non_fatal_empty_cycle(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(
        client,
        "fetch_feed",
        AsyncMock(side_effect=RSSFetchError("temporary outage")),
    )
    posts = await client.fetch_reddit_posts(
        [FEED],
        "fake-test-token",
        RedditStateStore(tmp_path / "state.sqlite3"),
    )
    assert posts == []


@pytest.mark.asyncio
async def test_not_modified_feed_returns_no_new_posts(tmp_path, monkeypatch) -> None:
    fetch_mock = AsyncMock(
        return_value=HTTPFeedResponse(304, b"", '"etag"', None)
    )
    monkeypatch.setattr(client, "fetch_feed", fetch_mock)
    posts = await client.fetch_reddit_posts(
        [FEED],
        "fake-test-token",
        RedditStateStore(tmp_path / "state.sqlite3"),
    )
    assert posts == []
    fetch_mock.assert_awaited_once()


@pytest.mark.asyncio
async def test_empty_feed_list_does_not_require_reddit_credentials(tmp_path) -> None:
    posts = await client.fetch_reddit_posts(
        [],
        "",
        RedditStateStore(tmp_path / "state.sqlite3"),
    )
    assert posts == []

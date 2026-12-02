from __future__ import annotations

import asyncio
import socket
from unittest.mock import AsyncMock

import aiohttp
import pytest
from aiohttp import web

from jersey.parsers.rss import RSSFetchError, fetch_feed


async def start_server(handler):
    app = web.Application()
    app.router.add_get("/feed", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    site = web.TCPSite(runner, "127.0.0.1", port)
    await site.start()
    return runner, f"http://127.0.0.1:{port}/feed"


@pytest.mark.asyncio
async def test_feed_retries_transient_server_errors_and_honours_semaphore(monkeypatch) -> None:
    requests = 0

    async def handler(request):
        nonlocal requests
        requests += 1
        if requests == 1:
            return web.Response(status=503)
        return web.Response(
            text="<rss><channel><item><guid>post-1</guid></item></channel></rss>",
            headers={"ETag": '"etag-1"', "Last-Modified": "Wed, 01 Jan 2025 00:00:00 GMT"},
            content_type="application/rss+xml",
        )

    runner, url = await start_server(handler)
    monkeypatch.setattr("jersey.parsers.rss.asyncio.sleep", AsyncMock())
    try:
        async with aiohttp.ClientSession() as session:
            result = await fetch_feed(
                session,
                url,
                semaphore=asyncio.Semaphore(1),
            )
        assert requests == 2
        assert result.status == 200
        assert result.etag == '"etag-1"'
        assert b"post-1" in result.body
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_conditional_request_accepts_not_modified_response() -> None:
    async def handler(request):
        assert request.headers["If-None-Match"] == '"cached"'
        assert request.headers["If-Modified-Since"] == "Wed, 01 Jan 2025 00:00:00 GMT"
        return web.Response(status=304, headers={"ETag": '"cached"'})

    runner, url = await start_server(handler)
    try:
        async with aiohttp.ClientSession() as session:
            result = await fetch_feed(
                session,
                url,
                etag='"cached"',
                last_modified="Wed, 01 Jan 2025 00:00:00 GMT",
            )
        assert result.status == 304
        assert result.body == b""
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_non_retryable_client_error_fails_without_retry(monkeypatch) -> None:
    requests = 0

    async def handler(request):
        nonlocal requests
        requests += 1
        return web.Response(status=404)

    runner, url = await start_server(handler)
    sleep = AsyncMock()
    monkeypatch.setattr("jersey.parsers.rss.asyncio.sleep", sleep)
    try:
        async with aiohttp.ClientSession() as session:
            with pytest.raises(RSSFetchError, match="non-retryable HTTP 404"):
                await fetch_feed(session, url, retries=3)
        assert requests == 1
        sleep.assert_not_awaited()
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_feed_response_size_is_bounded() -> None:
    async def handler(request):
        return web.Response(body=b"x" * (5 * 1024 * 1024 + 1))

    runner, url = await start_server(handler)
    try:
        async with aiohttp.ClientSession() as session:
            with pytest.raises(RSSFetchError, match="5 MiB size limit"):
                await fetch_feed(session, url, retries=1)
    finally:
        await runner.cleanup()

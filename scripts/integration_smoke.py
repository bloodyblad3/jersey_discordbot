from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import discord

from jersey.parsers.reddit.client import fetch_reddit_posts
from jersey.parsers.reddit.state import RedditStateStore


def required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        print(f"Missing required integration credential/configuration: {name}", file=sys.stderr)
        raise SystemExit(2)
    return value


async def check_discord() -> None:
    token = required("DISCORD_TOKEN")
    raw_guild_id = required("DISCORD_TEST_GUILD_ID")
    try:
        guild_id = int(raw_guild_id)
    except ValueError:
        print("DISCORD_TEST_GUILD_ID must be a numeric Discord guild ID.", file=sys.stderr)
        raise SystemExit(2) from None

    client = discord.Client(intents=discord.Intents.none())
    try:
        await client.login(token)
        if client.user is None:
            raise RuntimeError("Discord authentication returned no bot identity")
        guild = await client.fetch_guild(guild_id)
        print(
            f"Discord read-only smoke test passed (bot authenticated; test guild {guild.id} accessible)."
        )
    except discord.LoginFailure:
        print(
            "Discord authentication failed: the configured test bot token was rejected.",
            file=sys.stderr,
        )
        raise SystemExit(1) from None
    except discord.Forbidden:
        print(
            "Discord authorization failed: the test bot cannot access the configured test guild.",
            file=sys.stderr,
        )
        raise SystemExit(1) from None
    except discord.HTTPException as exc:
        print(f"Discord API request failed ({type(exc).__name__}).", file=sys.stderr)
        raise SystemExit(1) from None
    finally:
        await client.close()


async def check_reddit() -> None:
    token = required("REDLISTEN_KEY")
    subreddit = required("INTEGRATION_REDDIT_SUBREDDIT").removeprefix("r/").strip("/")
    if not subreddit or "/" in subreddit:
        print("INTEGRATION_REDDIT_SUBREDDIT must be one subreddit name.", file=sys.stderr)
        raise SystemExit(2)

    with TemporaryDirectory(prefix="jersey-reddit-integration-") as directory:
        database = Path(directory) / "reddit-state.sqlite3"
        store = RedditStateStore(database)
        try:
            await fetch_reddit_posts(
                [{"guild_id": 1, "subreddit": subreddit, "channel_id": 1}],
                token,
                store,
            )
            print("Reddit RSS read-only smoke test passed (provider response fetched and parsed).")
        except Exception as exc:
            # Do not print exception text: HTTP clients may include credential-bearing URLs.
            print(f"Reddit RSS integration failed ({type(exc).__name__}).", file=sys.stderr)
            raise SystemExit(1) from None


async def main(target: str) -> None:
    if target in {"discord", "both"}:
        await check_discord()
    if target in {"reddit", "both"}:
        await check_reddit()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", choices=("discord", "reddit", "both"), required=True)
    asyncio.run(main(parser.parse_args().target))

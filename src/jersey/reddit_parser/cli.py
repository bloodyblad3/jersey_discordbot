from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any

from dotenv import dotenv_values

from jersey.reddit_parser.client import run_fetch_from_environment
from jersey.reddit_parser.state import RedditStateStore


def _read_input() -> dict[str, Any]:
    try:
        value = json.load(sys.stdin)
    except json.JSONDecodeError as exc:
        raise ValueError("stdin did not contain valid JSON") from exc
    if not isinstance(value, dict):
        raise ValueError("stdin JSON must be an object")
    return value


def _write_output(value: dict[str, Any]) -> None:
    json.dump(value, sys.stdout, ensure_ascii=False, separators=(",", ":"))
    sys.stdout.write("\n")
    sys.stdout.flush()


async def _dispatch(operation: str, payload: dict[str, Any], database_path: str) -> dict[str, Any]:
    if operation == "fetch":
        posts = await run_fetch_from_environment(payload, database_path)
        return {"schema_version": 1, "posts": posts}
    store = RedditStateStore(database_path)
    items = payload.get("items", [])
    if not isinstance(items, list):
        raise ValueError("Input JSON field 'items' must be an array")
    if operation == "ack":
        updated = store.acknowledge(items)
    elif operation == "release":
        updated = store.release(items)
    else:
        raise ValueError(f"Unsupported operation: {operation}")
    return {"ok": True, "updated": updated}


def _load_parser_environment() -> None:
    """Load only parser settings from .env, never unrelated bot credentials."""
    dotenv_settings = dotenv_values()
    for key in ("FETCHLAYER_TOKEN", "REDDIT_STATE_DB", "LOG_LEVEL"):
        if not os.environ.get(key) and dotenv_settings.get(key):
            os.environ[key] = str(dotenv_settings[key])


def main(argv: list[str] | None = None) -> int:
    _load_parser_environment()
    parser = argparse.ArgumentParser(description="Independent Jersey Reddit RSS parser")
    parser.add_argument("operation", choices=("fetch", "ack", "release"))
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        stream=sys.stderr,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    database_path = os.environ.get("REDDIT_STATE_DB", "data/reddit_state.sqlite3")
    try:
        result = asyncio.run(_dispatch(args.operation, _read_input(), str(Path(database_path))))
        _write_output(result)
        return 0
    except (ValueError, OSError) as exc:
        logging.getLogger(__name__).error("Reddit parser failed: %s", exc)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

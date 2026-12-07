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

from jersey.parsers.reddit.client import run_fetch_from_environment
from jersey.parsers.reddit.state import RedditStateStore


def _read_input() -> dict[str, Any]:
    try:
        value = json.load(sys.stdin)
    except json.JSONDecodeError as exc:
        raise ValueError("stdin did not contain valid JSON") from exc
    if not isinstance(value, dict):
        raise ValueError("stdin JSON must be an object")
    return value


def _write_output(value: dict[str, Any]) -> None:
    """Write the JSON protocol as UTF-8 bytes, independent of Windows code pages."""
    payload = (json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    stdout_buffer = getattr(sys.stdout, "buffer", None)
    if stdout_buffer is not None:
        stdout_buffer.write(payload)
        stdout_buffer.flush()
        return

    # String-only streams are useful for tests and embedded callers.
    sys.stdout.write(payload.decode("utf-8"))
    sys.stdout.flush()


def _configure_stdio() -> None:
    """Use UTF-8 for child-process text streams on Windows and other locales."""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            errors = "backslashreplace" if stream is sys.stderr else "strict"
            reconfigure(encoding="utf-8", errors=errors)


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
    elif operation == "maintenance":
        return {"ok": True, "cleanup": store.cleanup()}
    else:
        raise ValueError(f"Unsupported operation: {operation}")
    return {"ok": True, "updated": updated}


def _load_parser_environment() -> None:
    """Load only parser settings from .env, never unrelated bot credentials."""
    dotenv_settings = dotenv_values()
    for key in ("REDLISTEN_KEY", "REDDIT_STATE_DB", "LOG_LEVEL"):
        if not os.environ.get(key) and dotenv_settings.get(key):
            os.environ[key] = str(dotenv_settings[key])


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    _load_parser_environment()
    parser = argparse.ArgumentParser(description="Independent Jersey Reddit RSS parser")
    parser.add_argument("operation", choices=("fetch", "ack", "release", "maintenance"))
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

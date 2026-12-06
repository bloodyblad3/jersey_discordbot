from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from typing import Any

from jersey.game_news_parser.client import fetch_sources


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Independent Jersey official game-news parser")
    parser.add_argument("operation", choices=("fetch",))
    args = parser.parse_args(argv)
    logging.basicConfig(
        level="INFO",
        stream=sys.stderr,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    try:
        payload: Any = json.load(sys.stdin)
        if not isinstance(payload, dict) or not isinstance(payload.get("sources"), list):
            raise ValueError("Input JSON must contain a sources array")
        articles = asyncio.run(fetch_sources(payload["sources"]))
        json.dump({"schema_version": 1, "articles": articles}, sys.stdout, ensure_ascii=False)
        sys.stdout.write("\\n")
        return 0
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        logging.getLogger(__name__).error("Game news parser failed: %s", exc)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

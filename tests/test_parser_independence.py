from __future__ import annotations

import ast
from pathlib import Path


def test_reddit_parser_has_no_discord_imports() -> None:
    package = Path(__file__).parents[1] / "src" / "jersey" / "parsers" / "reddit"
    for source in package.rglob("*.py"):
        tree = ast.parse(source.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported = [alias.name.split(".", 1)[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                imported = [(node.module or "").split(".", 1)[0]]
            else:
                continue
            assert "discord" not in imported
            assert "nextcord" not in imported

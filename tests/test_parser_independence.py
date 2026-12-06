from __future__ import annotations

import ast
from pathlib import Path


def test_standalone_parsers_have_no_discord_imports() -> None:
    root = Path(__file__).parents[1] / "src" / "jersey" / "parsers"
    packages = (root / "reddit", root / "game_news")
    for package in packages:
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

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import MagicMock

from jersey.cogs.reddit import RedditCog
from jersey.config import settings


def test_reddit_child_environment_excludes_discord_secrets(monkeypatch) -> None:
    monkeypatch.setenv("DISCORD_TOKEN", "discord-secret")
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///./private.db")
    monkeypatch.setenv("PATH", "/usr/bin")
    monkeypatch.setenv("PYTHONPATH", "existing-pythonpath")
    monkeypatch.setattr(settings, "redlisten_key", "redlisten-test-key")
    monkeypatch.setattr(settings, "reddit_state_db", Path("data/parser.sqlite3"))

    env = RedditCog(MagicMock())._parser_environment()

    assert env["PATH"] == "/usr/bin"
    expected_src_path = str(Path(__file__).resolve().parents[1] / "src")
    assert env["PYTHONPATH"] == os.pathsep.join(
        [expected_src_path, "existing-pythonpath"]
    )
    assert env["PYTHONIOENCODING"] == "utf-8"
    assert env["REDLISTEN_KEY"] == "redlisten-test-key"
    assert env["REDDIT_STATE_DB"] == "data/parser.sqlite3"
    assert "DISCORD_TOKEN" not in env
    assert "DATABASE_URL" not in env

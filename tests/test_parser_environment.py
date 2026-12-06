from __future__ import annotations

import os
from pathlib import Path

from jersey.services.process import build_child_process_environment


def test_parser_child_environment_preserves_runtime_paths_without_secrets(monkeypatch) -> None:
    monkeypatch.setenv("DISCORD_TOKEN", "discord-secret")
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///./private.db")
    monkeypatch.setenv("SENTRY_DSN", "https://secret@example.com/1")
    monkeypatch.setenv("PATH", "/usr/bin")
    monkeypatch.setenv("PYTHONPATH", "existing-pythonpath")

    env = build_child_process_environment(
        {
            "REDLISTEN_KEY": "redlisten-test-key",
            "REDDIT_STATE_DB": "data/parser.sqlite3",
            "FORTNITE_NEWS_LOCALE": "en-US",
            "LOG_LEVEL": "INFO",
        }
    )

    assert env["PATH"] == "/usr/bin"
    expected_src_path = str(Path(__file__).resolve().parents[1] / "src")
    assert env["PYTHONPATH"] == os.pathsep.join([expected_src_path, "existing-pythonpath"])
    assert env["PYTHONIOENCODING"] == "utf-8"
    assert env["REDLISTEN_KEY"] == "redlisten-test-key"
    assert env["REDDIT_STATE_DB"] == "data/parser.sqlite3"
    assert env["FORTNITE_NEWS_LOCALE"] == "en-US"
    assert env["LOG_LEVEL"] == "INFO"
    assert "DISCORD_TOKEN" not in env
    assert "DATABASE_URL" not in env
    assert "SENTRY_DSN" not in env

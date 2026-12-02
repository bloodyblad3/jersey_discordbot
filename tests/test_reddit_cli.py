from __future__ import annotations

from jersey.reddit_parser.cli import _load_parser_environment


def test_standalone_cli_loads_only_parser_settings(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text(
        "DISCORD_TOKEN=must-not-be-loaded\n"
        "FETCHLAYER_TOKEN=fetch-test-token\n"
        "REDDIT_STATE_DB=./data/parser.sqlite3\n"
        "LOG_LEVEL=DEBUG\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("DISCORD_TOKEN", raising=False)
    monkeypatch.delenv("FETCHLAYER_TOKEN", raising=False)
    monkeypatch.delenv("REDDIT_STATE_DB", raising=False)
    monkeypatch.delenv("LOG_LEVEL", raising=False)

    _load_parser_environment()

    import os

    assert os.environ["FETCHLAYER_TOKEN"] == "fetch-test-token"
    assert os.environ["REDDIT_STATE_DB"] == "./data/parser.sqlite3"
    assert os.environ["LOG_LEVEL"] == "DEBUG"
    assert "DISCORD_TOKEN" not in os.environ


def test_process_environment_overrides_dotenv_value(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("FETCHLAYER_TOKEN=dotenv-token\n", encoding="utf-8")
    monkeypatch.setenv("FETCHLAYER_TOKEN", "explicit-process-token")

    _load_parser_environment()

    import os

    assert os.environ["FETCHLAYER_TOKEN"] == "explicit-process-token"
